"""Commit files onto a branch through the GitHub Git Database API.

A commit made this way with the Actions token (GITHUB_TOKEN) and no author is
signed by GitHub, so it shows Verified without a signing key on the runner.
Unlike createCommitOnBranch it uploads each file as its own blob, so large
binaries (the MP3s) fit.

Usage: python3 scripts/api-commit.py <owner/repo> <branch> <message> <file>...
Needs GITHUB_TOKEN. With API_COMMIT_MODE=graphql it uses createCommitOnBranch
in chunks instead, which GitHub also signs for a personal token (PAT). A path that no longer exists is deleted. Files are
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


# 20 MB chunks drew a 504 from GitHub on 2026-12-02; 8 MB stays well under it.
CHUNK_BYTES = 8 * 1024 * 1024


def graphql_commits(repo, branch, message, paths):
    """createCommitOnBranch, in chunks of about 8 MB of file content.

    GitHub signs these for a personal token too (the Git Database API does
    so only for an app token such as GITHUB_TOKEN). Use this mode when the
    token is a PAT, for example to commit to another repository.
    """
    chunks, chunk, size = [], [], 0
    for path in paths:
        weight = os.path.getsize(path) if os.path.isfile(path) else 0
        if chunk and size + weight > CHUNK_BYTES:
            chunks.append(chunk)
            chunk, size = [], 0
        chunk.append(path)
        size += weight
    if chunk:
        chunks.append(chunk)
    query = ("mutation($input: CreateCommitOnBranchInput!) "
             "{ createCommitOnBranch(input: $input) { commit { oid } } }")
    for number, part in enumerate(chunks, 1):
        additions, deletions = [], []
        for path in part:
            if os.path.isfile(path):
                with open(path, "rb") as handle:
                    additions.append({"path": path, "contents": base64.b64encode(handle.read()).decode()})
            else:
                deletions.append({"path": path})
        headline = message if len(chunks) == 1 else f"{message} ({number}/{len(chunks)})"
        for attempt in range(1, 6):
            try:
                head = call("GET", f"/repos/{repo}/git/ref/heads/{branch}")["object"]["sha"]
                result = call("POST", "/graphql", {"query": query, "variables": {"input": {
                    "branch": {"repositoryNameWithOwner": repo, "branchName": branch},
                    "expectedHeadOid": head,
                    "message": {"headline": headline},
                    "fileChanges": {"additions": additions, "deletions": deletions},
                }}})
            except urllib.error.HTTPError as error:
                # A 5xx (a 504 on a large chunk) is GitHub being slow, not a refusal.
                if error.code < 500:
                    raise
                result = {"errors": f"HTTP {error.code}"}
            commit = ((result.get("data") or {}).get("createCommitOnBranch") or {}).get("commit")
            if commit:
                print(commit["oid"])
                break
            print(f"api-commit: chunk {number} refused, attempt {attempt}: {result.get('errors')}", file=sys.stderr)
            time.sleep(attempt * 2)
        else:
            print(f"api-commit: chunk {number} refused 5 times", file=sys.stderr)
            return 1
    return 0


def main():
    repo, branch, message, *paths = sys.argv[1:]
    if not paths:
        print("api-commit: no files given", file=sys.stderr)
        return 2
    if os.environ.get("API_COMMIT_MODE") == "graphql":
        return graphql_commits(repo, branch, message, paths)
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
