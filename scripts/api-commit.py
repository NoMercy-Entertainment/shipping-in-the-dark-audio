"""Commit files onto a branch through the GitHub Git Database API.

A commit made this way with the Actions token (GITHUB_TOKEN) and no author is
signed by GitHub, so it shows Verified without a signing key on the runner.
Unlike createCommitOnBranch it uploads each file as its own blob, so large
binaries (the MP3s) fit.

Usage: python3 scripts/api-commit.py <owner/repo> <branch> <message> <file>...
Needs GITHUB_TOKEN. A path that no longer exists is deleted. Files are
committed as plain files (mode 100644).
Prints the new commit sha. When the branch moves meanwhile, it rebuilds the
tree on the new head and tries again; only the given paths change.
"""

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")


def call(method, path, body=None):
    request = urllib.request.Request(
        f"{API}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=300) as response:
        return json.load(response)


def tree_entries(repo, paths):
    entries = []
    for path in paths:
        sha = None
        if os.path.isfile(path):
            with open(path, "rb") as handle:
                content = base64.b64encode(handle.read()).decode()
            sha = call("POST", f"/repos/{repo}/git/blobs", {"content": content, "encoding": "base64"})["sha"]
        entries.append({"path": path, "mode": "100644", "type": "blob", "sha": sha})
    return entries


def main():
    repo, branch, message, *paths = sys.argv[1:]
    if not paths:
        print("api-commit: no files given", file=sys.stderr)
        return 2
    entries = tree_entries(repo, paths)
    for attempt in range(1, 6):
        head = call("GET", f"/repos/{repo}/git/ref/heads/{branch}")["object"]["sha"]
        base_tree = call("GET", f"/repos/{repo}/git/commits/{head}")["tree"]["sha"]
        tree = call("POST", f"/repos/{repo}/git/trees", {"base_tree": base_tree, "tree": entries})
        if tree["sha"] == base_tree:
            print("api-commit: no changes", file=sys.stderr)
            return 0
        commit = call("POST", f"/repos/{repo}/git/commits",
                      {"message": message, "tree": tree["sha"], "parents": [head]})
        try:
            call("PATCH", f"/repos/{repo}/git/refs/heads/{branch}", {"sha": commit["sha"], "force": False})
        except urllib.error.HTTPError as error:
            if error.code != 422:
                raise
            print(f"api-commit: {branch} moved, attempt {attempt}; retrying", file=sys.stderr)
            time.sleep(attempt * 2)
            continue
        print(commit["sha"])
        return 0
    print("api-commit: refused 5 times", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
