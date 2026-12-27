"""Generated regression check. Static evidence complements the normal test suite."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess


def git(*args):
    return subprocess.check_output(["git", *args]).decode("utf-8", "surrogateescape")


def bugfix(pr):
    return (re.match(r"^(?:hot|bug)?fix/", pr["head"]["ref"], re.I)
            or re.match(r"^(?:hot|bug)?fix(?:\([^)]+\))?!?:", pr["title"].strip(), re.I)
            or any(label["name"].casefold() in ("bug", "regression") for label in pr["labels"]))


def cited_run(pr, slug):
    # A reviewer verifies the run and its relevance. Never fetch author-supplied URLs.
    owner = re.escape(slug.split("/")[0])
    body = re.sub(r"<!--.*?(?:-->|$)|```.*?(?:```|$)", "", pr.get("body") or "", flags=re.S)
    for line in body.splitlines():
        m = re.fullmatch(rf"Regression: (existing|cross-repo) https://github\.com/({owner}/[\w.-]+)/actions/"
                         r"runs/[1-9]\d*(?:/job/[1-9]\d*)? (.+)", line.strip(), re.I)
        if m and (m[1].lower() == "existing") == (m[2].lower() == slug.lower()):
            if sum(c.isalpha() for c in m[3]) >= 12:
                return True
    return False


def runtime(path):
    if path.startswith((".github/", "docs/", "tours/")):
        return False
    if re.search(r"(?:^|/)(?:test_|__tests__/|tests?/)|(?:_test\.go|\.(?:test|spec)\.\w+)$", path):
        return False
    return bool(re.search(r"\.(?:go|sql|sol|[cm]?[jt]sx?|py|sh)$", path))


def selected(path, revision="HEAD"):
    if set(path.split("/")) & {"node_modules", "dist", "coverage", ".next"}:
        return False
    return bool(re.fullmatch(r"scripts/.+\.test\.mjs", path))


# Strip comments and hide punctuation inside literals before finding active test bodies.
LEX = re.compile(r"""//[^\n]*|/\*.*?\*/|`(?:\\.|[^`\\])*`|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", re.S)
START = re.compile(r"(?m)^[ \t]*(?:await\s+)?(?:\w+\.)?(?:it|test)\s*(?:\.each\s*\([^;]*?\)\s*)?"
                   r"\([^;]*?(?:=>|function\s*\([^)]*\))\s*\{")
CHECK = re.compile(r"\b(?:assert(?:\.\w+)?|expect)\s*\(")


def evidence(path, source):

    def mask(m):
        literal = m[0]
        if literal.startswith("/"):
            return " " + "\n" * literal.count("\n")
        return "Q" + literal.encode().hex()

    code = LEX.sub(mask, source)
    if re.search(r"\b(?:describe|suite)\.(?:skip|todo|only)\s*\(|\b(?:xdescribe|fdescribe)\s*\(", code):
        return Counter()
    checks = Counter()
    braces = re.compile(r"[{}]")
    for match in START.finditer(code):
        depth = 1
        for brace in braces.finditer(code, match.end()):
            depth += 1 if brace[0] == "{" else -1
            if depth == 0:
                break
        if depth:
            continue
        body = code[match.end():brace.start()]
        if re.search(r"\.(?:skip|todo)\s*\(|\b(?:skip|todo)\s*:(?!\s*false\b)", code[match.start():brace.start()]):
            continue
        if ".each" in match[0]:
            body += match[0].split(".each", 1)[1].split(")(", 1)[0]
        # Include data rows and changed expected values. Formatting and deletions add no tokens.
        if CHECK.search(body):
            checks.update(re.findall(r"\w+|[!=<>]=|[<>!]", body))
    return checks


def evaluate(event):
    pr = event["pull_request"]
    if not bugfix(pr):
        return "ordinary"
    if git("rev-parse", "HEAD^1", "HEAD^2").splitlines() != [pr["base"]["sha"], pr["head"]["sha"]]:
        raise SystemExit("Expected the pull_request merge checkout with both parents at fetch-depth 2.")
    changes = iter(git("diff", "--name-status", "-z", "-M", "HEAD^1", "HEAD").split("\0")[:-1])
    product = False
    tests = []
    for status in changes:
        old = next(changes)
        path = next(changes) if status.startswith("R") else old
        product |= runtime(old) or runtime(path)
        tests.append((None if status == "A" else old, None if status == "D" else path))
    if not product:
        return "non-runtime"
    # Compare the whole selected diff so moving tests between files adds no coverage.
    before, after = Counter(), Counter()
    for old, path in tests:
        if old and selected(old, "HEAD^1"):
            before.update(evidence(old, git("show", "HEAD^1:" + old)))
        if path and selected(path):
            after.update(evidence(path, git("show", "HEAD:" + path)))
    if after - before:
        return "test"
    return "reference" if cited_run(pr, event["repository"]["full_name"]) else "missing"


if __name__ == "__main__":
    result = evaluate(json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()))
    if result == "missing":
        raise SystemExit("::error::Add a regression test selected by this repository's CI. For existing or "
                         "cross-repo coverage add one PR body line: Regression: existing https://github.com/"
                         "OWNER/REPO/actions/runs/RUN_ID explain the specific test and why it covers the fix. "
                         "Use cross-repo instead of existing for a different repository.")
    if result == "reference":
        print("::warning::Review the cited Actions run and confirm the named regression covers this change.")
    print("Regression evidence:", result)
