"""realm-git battery. L1: every view answers by name. L2: each figure reconciled exactly
against `git` run over a bare clone of the same pinned commit.

The battery first checks that realm.yml declares version 0.1.5 and its dev-vocabulary requirement.

Reads APPLIANCE and AUTH (user:pass; EMBABEL_AUTH is accepted too)."""
import base64, collections, datetime, json, os, re, subprocess, sys, tempfile, urllib.request

# The battery refuses to run unless realm.yml declares the version and the vocabulary requirement
# it was written against. It reads the file with the standard library, so it understands only a
# small YAML subset: the one this realm.yml is written in. Every line of the file has to fit that
# subset, and any line that does not fails both checks, rather than being guessed at.
EXPECTED_VERSION = "0.1.5"
EXPECTED_REQUIRES = {"dev-vocabulary": "[0.3.0,1.0.0)"}

# What a line of the subset may look like. A value is a plain word or phrase: no quotes, no #, no
# colon followed by a space, and nothing at the start that YAML would read as syntax. A key is at
# most 64 characters, because YAML readers such as libyaml refuse a key over 1024.
KEY = r"[a-z][a-z0-9-]{0,63}"
SCALAR = r"[A-Za-z0-9][A-Za-z0-9 ./@_+-]*(?::[A-Za-z0-9/][A-Za-z0-9 ./@_+-]*)*(?<! )"
TOP_VALUE = re.compile(rf"({KEY}): ({SCALAR})")
TOP_BLOCK = re.compile(rf"({KEY}): \|")
TOP_OPEN = re.compile(rf"({KEY}):")
LIST_ITEM = re.compile(rf"  - {SCALAR}")
MAP_ENTRY = re.compile(r'  ([a-z0-9][a-z0-9-]{0,63}): "([^"\\]*)"')
MAP_COMMENT = re.compile(r"  #( .*)?")


class OutsideSubset(Exception):
    """realm.yml has a line the battery does not read; the message says which and why."""


def read_subset(path):
    """Reads the top-level keys of a file in the subset into {key: (line, value)}. The value is the
    text of a one-line value, a dict for a map of quoted strings, or None for a literal block or a
    list. Raises OutsideSubset for the first line that does not fit."""
    with open(path, "rb") as f:
        pieces = f.read().split(b"\n")
    lines = []
    for number, piece in enumerate(pieces, 1):
        if piece.endswith(b"\r") and number < len(pieces):
            piece = piece[:-1]
        if any(byte < 0x20 or byte > 0x7E for byte in piece):
            raise OutsideSubset(f"not plain ASCII (line {number})")
        lines.append(piece.decode("ascii"))
    if lines and lines[-1] == "":
        lines.pop()

    top = {}
    at = 0
    while at < len(lines):
        number, line = at + 1, lines[at]
        if line == "":
            at += 1
            continue
        if line.startswith(" "):
            raise OutsideSubset(f"an indented line before the first key (line {number})")
        # The lines under this key run up to the next line that starts at column 0.
        end = at + 1
        while end < len(lines) and (lines[end] == "" or lines[end].startswith(" ")):
            end += 1
        under = [(n + 1, lines[n]) for n in range(at + 1, end) if lines[n] != ""]
        at = end

        value = TOP_VALUE.fullmatch(line)
        block = TOP_BLOCK.fullmatch(line)
        open_ = TOP_OPEN.fullmatch(line)
        match = value or block or open_
        if not match:
            raise OutsideSubset(f"a top-level line that is not key: value, key: | or key: (line {number})")
        key = match.group(1)
        if key in top:
            raise OutsideSubset(f"{key} declared more than once (lines {top[key][0]}, {number})")

        if value:
            if under:
                raise OutsideSubset(f"an indented line after a one-line value (line {under[0][0]})")
            top[key] = (number, value.group(2))
        elif block:
            for i, (n, text) in enumerate(under):
                if not text.startswith("  ") or (i == 0 and text[2:3] in ("", " ")):
                    raise OutsideSubset(f"a literal block line not indented by two spaces (line {n})")
            top[key] = (number, None)
        elif not under:
            raise OutsideSubset(f"nothing under {key}: (line {number})")
        elif under[0][1].startswith("  - "):
            for n, text in under:
                if not LIST_ITEM.fullmatch(text):
                    raise OutsideSubset(f"a line that is not a list item under {key}: (line {n})")
            top[key] = (number, None)
        else:
            entries, seen = {}, {}
            for n, text in under:
                if MAP_COMMENT.fullmatch(text):
                    continue
                entry = MAP_ENTRY.fullmatch(text)
                if not entry:
                    raise OutsideSubset(f'a line that is not name: "value" under {key}: (line {n})')
                name = entry.group(1)
                if name in seen:
                    raise OutsideSubset(f"{name} declared more than once (lines {seen[name]}, {n})")
                seen[name] = n
                entries[name] = entry.group(2)
            if not entries:
                raise OutsideSubset(f"nothing under {key}: but comments (line {number})")
            top[key] = (number, entries)
    return top


def read_realm_metadata():
    """Returns (version, requires). Each is a value, None when absent, or a string saying why it
    cannot be read. requires is a dict of its entries when it is a map."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "realm.yml")
    try:
        top = read_subset(path)
    except OutsideSubset as e:
        reason = f"realm.yml is outside the subset the battery reads: {e}"
        return reason, reason
    version = top.get("version")
    if version is not None:
        number, version = version
        if not isinstance(version, str):
            version = f"an unreadable version line (line {number})"
    requires = top.get("requires")
    if requires is not None:
        number, requires = requires
        if not isinstance(requires, dict):
            requires = f"no requires map (line {number})"
    return version, requires


print("== Metadata: realm.yml ==")
metadata_failures = 0
version, requires = read_realm_metadata()
if isinstance(requires, dict):
    vocabulary = requires.get("dev-vocabulary")
else:
    vocabulary = requires
for name, expected, actual in [
    ("version", EXPECTED_VERSION, version),
    ("requires dev-vocabulary", EXPECTED_REQUIRES["dev-vocabulary"], vocabulary),
]:
    if expected == actual:
        print(f"  ok   {name} = {expected}")
    else:
        metadata_failures += 1
        print(f"  FAIL {name}: expected {expected}, got {actual}")
if metadata_failures:
    print(f"DRIFT FOUND: {metadata_failures} metadata check(s) failed")
    sys.exit(1)

APPLIANCE = os.environ.get("APPLIANCE", "http://127.0.0.1:11043").rstrip("/")
AUTH = os.environ.get("AUTH") or os.environ.get("EMBABEL_AUTH")
if not AUTH:
    sys.exit("set AUTH=user:pass")
REPO = "https://github.com/embabel-worlds/realm-git"
SHA = "b02ef8960b1b961b09dd1308f0a13f10fc3e6d4d"     # v0.1.0
PROJECT = f"{REPO}@{SHA}"
HDR = {"Authorization": "Basic " + base64.b64encode(AUTH.encode()).decode(), "Content-Type": "application/json"}

# Whether an answer is the whole truth is the engine's to say, beside the rows: short() from the
# battery library (tests/lib, pinned from embabel-worlds/realm-spec) is None when it is, else the
# line to print in place of the figure, `REFUSED: <why>` or `PARTIAL <figure>: <the engine's reason>`.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from short import short  # noqa: E402


failures = 0
last_short = None  # what the latest view said about its own rows; the checks that follow read them


def check(name, expected, actual):
    global failures
    if last_short:
        failures += 1
        print(f"  FAIL {name}: expected {str(expected)[:300]}, got {last_short}")
    elif expected == actual:
        print(f"  ok   {name} = {str(expected)[:100]}")
    else:
        failures += 1
        print(f"  FAIL {name}: expected {str(expected)[:300]}, got {str(actual)[:300]}")

def view(name, args):
    global last_short
    req = urllib.request.Request(f"{APPLIANCE}/api/v1/views/{name}/invoke",
                                 json.dumps({"args": args}).encode(), HDR)
    with urllib.request.urlopen(req, timeout=600) as r:
        body = json.load(r)
    if "data" not in body:
        raise SystemExit(f"view {name} answered without data: {json.dumps(body)[:500]}")
    last_short = short(body, len(body["data"] or []))
    return body["data"] or []

work = tempfile.mkdtemp()
git_dir = os.path.join(work, "repo.git")
subprocess.run(["git", "clone", "-q", "--bare", REPO + ".git", git_dir], check=True)
def git(*a):
    return subprocess.run(["git", "--git-dir", git_dir, *a], check=True, capture_output=True, text=True).stdout

print("== L0: ground truth, from git directly ==")
year_ago = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")
log = [l.split("\x1f") for l in git("log", "--format=%H\x1f%aI\x1f%P", SHA).splitlines()]
commits = [(h, datetime.datetime.fromisoformat(at).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), p.split())
           for h, at, p in log]
window = [c for c in commits if c[1] >= year_ago]
churn = collections.Counter()
for h, at, parents in window:
    if len(parents) > 1:
        continue
    names = git("diff-tree", "--root", "--no-commit-id", "--name-only", "-r", h).split()
    for path in names[:100]:
        churn[path] += 1
tip_numstat = {}
for line in git("diff-tree", "--root", "--no-commit-id", "--numstat", "-r", SHA).splitlines():
    a, d, path = line.split("\t")
    tip_numstat[path] = (int(a), int(d))
blame_file = "realm.yml"
blame = {}
for line in git("blame", "--porcelain", SHA, "--", blame_file).splitlines():
    parts = line.split()
    if len(parts) >= 3 and len(parts[0]) == 40 and parts[1].isdigit() and parts[2].isdigit():
        blame[int(parts[2])] = parts[0]
history_file = "views/git.yml"
touched = set(git("log", "--format=%H", SHA, "--", history_file).split())
print(f"  {len(commits)} commits, {len(window)} in the last 365 days; tip changes {len(tip_numstat)} files; "
      f"{blame_file} has {len(blame)} lines")

print("== L1+L2: every view by name, reconciled ==")
rows = view("GitCommits", {"project": PROJECT, "limit": 1000})
check("GitCommits: commits in the window", sorted(c[0] for c in window), sorted(r["sha"] for r in rows))
check("GitCommits: newest first", window[0][0] if window else None, rows[0]["sha"] if rows else None)

rows = view("GitCommitCharacter", {"project": PROJECT, "limit": 1000})
check("GitCommitCharacter: one row per commit", sorted(c[0] for c in window), sorted(r["sha"] for r in rows))
check("GitCommitCharacter: every commit characterised", True, all(r["character"] for r in rows))

rows = view("GitCharacterMix", {"project": PROJECT})
check("GitCharacterMix: commits summed over author kinds", len(window), sum(r["commits"] for r in rows))

rows = view("GitChanges", {"project": PROJECT, "sha": SHA})
check("GitChanges: files of the tip commit", sorted(tip_numstat), sorted(r["path"] for r in rows))
check("GitChanges: lines added and deleted per file", tip_numstat, {r["path"]: (r["added"], r["deleted"]) for r in rows})

rows = view("GitBlame", {"file": f"{PROJECT}!{blame_file}"})
got = {}
for r in rows:
    for n in range(r["fromLine"], r["toLine"] + 1):
        got[n] = r["commit"]
check("GitBlame: every line covered once", sorted(blame), sorted(got))
check("GitBlame: the commit behind each line", {n: s[:7] for n, s in blame.items()}, got)

for line in (1, max(blame)):
    rows = view("GitBlameLine", {"file": f"{PROJECT}!{blame_file}", "line": line})
    check(f"GitBlameLine: line {line}", [blame[line]], [r["sha"] for r in rows])

rows = view("FileChurn", {"project": PROJECT, "limit": 1000})
check("FileChurn: commits per path", dict(churn), {r["path"]: r["commits"] for r in rows})
rows = view("FileChurn", {"project": PROJECT, "under": "views/", "limit": 1000})
check("FileChurn: under is a prefix", {p: n for p, n in churn.items() if p.startswith("views/")},
      {r["path"]: r["commits"] for r in rows})

rows = view("GitLineHistory", {"lines": f"{PROJECT}!{history_file}#1-10"})
check("GitLineHistory: answers", True, len(rows) > 0)
check("GitLineHistory: every change is a commit that touched the file", True, all(r["sha"] in touched for r in rows))
check("GitLineHistory: ends at the commit that wrote the lines", True, bool(rows) and rows[-1]["created"] is True)

if failures:
    print(f"DRIFT FOUND: {failures} check(s) failed")
    sys.exit(1)
print("ALL CHECKS PASS")
