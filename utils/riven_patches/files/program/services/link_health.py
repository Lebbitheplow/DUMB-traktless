"""Find library files that no longer play and have Riven fetch them again.

Two kinds of breakage are handled:

* missing    - the symlink's target is gone from the debrid mount.
* unplayable - the target is listed but cannot be read (the provider answers
               404), which a symlink check alone never notices.

Riven's own ``fix_broken_symlinks`` is not used because it resets every link it
cannot resolve at once, with no check that the mount is actually up, and only
looks at one mount.

Because a repair discards the item's current file, everything here leans towards
doing nothing: a mount that is missing, empty or has lost a large share of its
links at once is left alone, a link must stay broken for a while before it
counts, and read failures are ignored while the provider as a whole is failing.

``symlink.link_health_mode`` selects ``off``, ``report`` (the default: log and
write the report, change nothing) or ``repair``.
"""

import json
import os
import subprocess
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from loguru import logger

HOUR = 3600
DAY = 24 * HOUR

MISSING_GRACE = 1 * HOUR  # A link must stay dead this long before it counts.
MAX_DEAD_SHARE = 0.20  # Above this, assume the mount is at fault.
MIN_LINKS_FOR_SHARE = 20

PROBE_TIMEOUT = 45
PROBE_RETRY_AFTER = 3 * HOUR
PROBE_RECHECK_AFTER = 14 * DAY
UNPLAYABLE_FAILURES = 3
UNPLAYABLE_SPAN = 12 * HOUR
MAX_PROBE_FAILURE_SHARE = 0.40
MAX_PROBE_TIMEOUTS = 3
MIN_CONTROLS = 3

MAX_REPAIRS = 3  # Per link, per REPAIR_WINDOW.
REPAIR_WINDOW = 30 * DAY


@dataclass
class Link:
    path: str
    target: str
    created: float

    @property
    def mount(self) -> str:
        """The directory that holds this target's torrent folder."""
        head, marker, _ = self.target.partition("/__all__/")
        if marker:
            return f"{head}/__all__"
        return os.path.dirname(os.path.dirname(self.target))


@dataclass
class Findings:
    total: int = 0
    missing: list[Link] = field(default_factory=list)
    unplayable: list[Link] = field(default_factory=list)
    waiting: int = 0
    held: dict[str, str] = field(default_factory=dict)
    probed: Counter = field(default_factory=Counter)


# -- scanning ----------------------------------------------------------------


def collect_links(library: Path) -> list[Link]:
    links = []
    for root, dirs, files in os.walk(library):
        for name in files + dirs:
            path = os.path.join(root, name)
            try:
                if os.path.islink(path):
                    links.append(
                        Link(path, os.readlink(path), os.lstat(path).st_mtime)
                    )
            except FileNotFoundError:
                continue  # Replaced while we were walking.
    return links


def find_dead_links(links: list[Link]) -> tuple[list[Link], dict[str, str]]:
    """Return (dead links, {mount: reason it was left alone})."""
    dead, held = [], {}
    by_mount = defaultdict(list)
    for link in links:
        by_mount[link.mount].append(link)

    for mount, mount_links in by_mount.items():
        try:
            folders = set(os.listdir(mount))
        except OSError as e:
            held[mount] = f"cannot be listed ({e.strerror})"
            continue
        if not folders:
            held[mount] = "is empty"
            continue

        contents: dict[str, set] = {}
        mount_dead = []
        try:
            for link in mount_links:
                relative = os.path.relpath(link.target, mount)
                if relative.split("/", 1)[0] not in folders:
                    mount_dead.append(link)
                    continue
                parent, name = os.path.split(link.target)
                if parent not in contents:
                    try:
                        contents[parent] = set(os.listdir(parent))
                    except (FileNotFoundError, NotADirectoryError):
                        contents[parent] = set()
                if name not in contents[parent]:
                    mount_dead.append(link)
        except OSError as e:
            held[mount] = f"failed while being read ({e.strerror})"
            continue

        share = len(mount_dead) / len(mount_links)
        if len(mount_links) >= MIN_LINKS_FOR_SHARE and share > MAX_DEAD_SHARE:
            held[mount] = (
                f"has {len(mount_dead)} of {len(mount_links)} links dead, "
                "which looks like a mount or account problem"
            )
            continue
        dead.extend(mount_dead)
    return dead, held


# -- read probes -------------------------------------------------------------


def probe(path: str) -> str:
    """Read the start of a file: 'ok', 'failed', or 'timeout'.

    Runs in a child process because a stuck FUSE read cannot be interrupted from
    a Python thread.
    """
    try:
        result = subprocess.run(
            ["head", "-c", "4096", "--", path],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=PROBE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return "timeout"
    return "ok" if result.returncode == 0 and result.stdout else "failed"


def choose_probes(links: list[Link], state: dict, limit: int, now: float) -> list[Link]:
    """Pick links to read: failing ones due a retry, then new, then stalest.

    At most half are retries, so every run also reads files expected to work.
    Those are what tell a dead file apart from a provider outage.
    """
    failing, checked = state["failing"], state["checked"]
    retries = sorted(
        (
            link
            for link in links
            if link.path in failing
            and now - failing[link.path]["last"] >= PROBE_RETRY_AFTER
        ),
        key=lambda link: failing[link.path]["last"],
    )[: limit // 2]

    others = [link for link in links if link.path not in failing]
    never = sorted(
        (link for link in others if link.path not in checked),
        key=lambda link: -link.created,
    )
    known = sorted(
        (link for link in others if link.path in checked),
        key=lambda link: checked[link.path],
    )
    due = [l for l in known if now - checked[l.path] >= PROBE_RECHECK_AFTER]
    chosen = (never + due)[: limit - len(retries)]
    # With nothing else due, still read a few good files to judge the provider by.
    if retries and len(chosen) < MIN_CONTROLS:
        chosen += [l for l in known if l not in due][: MIN_CONTROLS - len(chosen)]
    return retries + chosen


def run_probes(
    chosen: list[Link], state: dict, now: float, probe_fn: Callable[[str], str] = probe
) -> Counter:
    """Probe links and record the outcome per mount, unless a mount is failing."""
    failing, checked = state["failing"], state["checked"]
    totals: Counter = Counter()
    by_mount = defaultdict(list)
    for link in chosen:
        by_mount[link.mount].append(link)

    for mount, mount_links in by_mount.items():
        results = []
        timeouts = 0
        for link in mount_links:
            outcome = probe_fn(link.path)
            totals[outcome] += 1
            results.append((link, outcome))
            timeouts += outcome == "timeout"
            if timeouts >= MAX_PROBE_TIMEOUTS:
                break

        for link, outcome in results:
            if outcome == "ok":
                checked[link.path] = now
                failing.pop(link.path, None)

        # Judge the provider only on files that were not already known to fail.
        fresh = [o for link, o in results if link.path not in failing]
        good = fresh.count("ok")
        bad = len(fresh) - good
        if (
            timeouts >= MAX_PROBE_TIMEOUTS
            or not good
            or (bad >= 3 and bad / len(fresh) > MAX_PROBE_FAILURE_SHARE)
        ):
            if any(outcome != "ok" for _, outcome in results):
                logger.warning(
                    f"Link health: ignoring read failures on {mount}, the provider "
                    f"looks unhealthy ({good} of {len(fresh)} test reads worked)"
                )
            continue

        for link, outcome in results:
            if outcome != "failed":
                continue
            record = failing.setdefault(
                link.path, {"target": link.target, "first": now, "count": 0}
            )
            record["count"] += 1
            record["last"] = now
    return totals


def is_unplayable(record: Optional[dict]) -> bool:
    return bool(
        record
        and record["count"] >= UNPLAYABLE_FAILURES
        and record["last"] - record["first"] >= UNPLAYABLE_SPAN
    )


# -- state -------------------------------------------------------------------


def load_state(path: Path) -> dict:
    state = {"dead_since": {}, "failing": {}, "checked": {}, "repairs": {}}
    try:
        state.update(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        logger.warning(f"Link health: starting afresh, could not read {path}: {e}")
    return state


def write_json(path: Path, data: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def prune_state(state: dict, links: list[Link], now: float) -> None:
    """Forget links that are gone, or that now point somewhere else."""
    targets = {link.path: link.target for link in links}
    for name in ("dead_since", "failing"):
        state[name] = {
            path: record
            for path, record in state[name].items()
            if targets.get(path) == record["target"]
        }
    state["checked"] = {p: t for p, t in state["checked"].items() if p in targets}
    state["repairs"] = {
        path: recent
        for path, times in state["repairs"].items()
        if (recent := [t for t in times if now - t < REPAIR_WINDOW])
    }


# -- checking ----------------------------------------------------------------


def check(
    library: Path,
    state: dict,
    probes: int,
    now: float,
    probe_fn: Callable[[str], str] = probe,
) -> Findings:
    """Scan the library, update ``state`` and return what is confirmed broken."""
    links = collect_links(library)
    prune_state(state, links, now)
    dead, held = find_dead_links(links)
    findings = Findings(total=len(links), held=held)

    dead_paths = {link.path for link in dead}
    dead_since = state["dead_since"]
    for path in [p for p in dead_since if p not in dead_paths]:
        # A held mount tells us nothing, so its links keep their history.
        if Link(path, dead_since[path]["target"], 0).mount not in held:
            del dead_since[path]
    for link in dead:
        record = dead_since.setdefault(link.path, {"target": link.target, "since": now})
        if now - record["since"] >= MISSING_GRACE:
            findings.missing.append(link)
        else:
            findings.waiting += 1

    alive = [l for l in links if l.path not in dead_paths and l.mount not in held]
    if probes > 0:
        chosen = choose_probes(alive, state, probes, now)
        findings.probed = run_probes(chosen, state, now, probe_fn)
    findings.unplayable = [
        l for l in alive if is_unplayable(state["failing"].get(l.path))
    ]
    return findings


def select_batch(findings: Findings, state: dict, limit: int) -> list[tuple[Link, str]]:
    """Choose what to repair now: movies first, then whole seasons together.

    Keeping a season together lets one season pack satisfy every episode.
    """
    broken = [(link, "missing") for link in findings.missing]
    broken += [(link, "unplayable") for link in findings.unplayable]
    groups = defaultdict(list)
    for link, reason in broken:
        if len(state["repairs"].get(link.path, ())) < MAX_REPAIRS:
            groups[os.path.dirname(link.path)].append((link, reason))

    batch: list[tuple[Link, str]] = []
    for _, group in sorted(groups.items(), key=lambda g: (len(g[1]) > 1, g[0])):
        if batch and len(batch) + len(group) > limit:
            continue
        batch.extend(group)
        if len(batch) >= limit:
            break
    return batch


# -- scheduled run -----------------------------------------------------------


def run_link_health(queue_item: Callable[[str], None]) -> None:
    """Scheduled entry point. ``queue_item`` hands a reset item back to Riven."""
    from program.services.downloaders.refusal import is_refusing
    from program.services.link_repair import repair
    from program.settings.manager import settings_manager
    from program.utils import data_dir_path

    settings = settings_manager.settings.symlink
    mode = settings.link_health_mode
    if mode not in ("report", "repair"):
        return

    data_dir = Path(data_dir_path)
    state_file = data_dir / "link_health_state.json"
    state = load_state(state_file)
    now = time.time()
    findings = check(Path(settings.library_path), state, settings.link_health_probes, now)

    for mount, reason in findings.held.items():
        logger.warning(f"Link health: leaving {mount} alone, it {reason}")

    repaired, unmanaged = 0, 0
    if mode == "repair" and is_refusing():
        logger.warning("Link health: no links cleared, the debrid service takes no new torrents")
        mode = "report"
    if mode == "repair":
        for link, reason in select_batch(findings, state, settings.link_health_batch):
            try:
                ids = repair(link, reason, data_dir / "link_health_journal.jsonl")
            except Exception as e:
                logger.error(f"Link health: could not repair {link.path}: {e}")
                continue
            if ids is None:
                unmanaged += 1
                # Counts as an attempt so it stops taking a place in the batch.
                state["repairs"][link.path] = [now] * MAX_REPAIRS
                continue
            if not ids:
                continue
            repaired += 1
            state["repairs"].setdefault(link.path, []).append(now)
            for item_id in ids:
                queue_item(item_id)

    write_json(state_file, state)
    write_json(
        data_dir / "link_health_report.json",
        {
            "time": now,
            "mode": mode,
            "links": findings.total,
            "held": findings.held,
            "waiting": findings.waiting,
            "probed": dict(findings.probed),
            "missing": [vars(link) for link in findings.missing],
            "unplayable": [vars(link) for link in findings.unplayable],
        },
    )
    logger.log(
        "FILES",
        f"Link health ({mode}): {findings.total} links, {len(findings.missing)} missing, "
        f"{len(findings.unplayable)} unplayable, {findings.waiting} newly dead, "
        f"{sum(findings.probed.values())} read-tested, {repaired} sent for replacement"
        + (f", {unmanaged} not managed by Riven" if unmanaged else ""),
    )
