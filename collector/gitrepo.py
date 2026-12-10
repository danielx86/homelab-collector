"""Private git repo for reports and snapshots, pushed with a deploy key. Config:

git:
  repo_url: git@github.com:owner/private-repo.git
  dir: /reports                 # persistent volume; cloned on first use
  branch: main
  author_name: homelab-collector
  author_email: collector@example.invalid
Secret: git_deploy_key (private key with write access to that one repo). known_hosts kept in <state>/known_hosts.
"""
import os
import subprocess
import tempfile
from pathlib import Path


class Repo:
    def __init__(self, cfg):
        self.url, self.dir = cfg.get("git.repo_url"), Path(cfg.get("git.dir", "/reports"))
        self.branch = cfg.get("git.branch", "main")
        state = Path(cfg.get("state.dir", "/state"))
        state.mkdir(parents=True, exist_ok=True)
        key = cfg.secret("git_deploy_key")
        self.env = dict(os.environ, GIT_AUTHOR_NAME=cfg.get("git.author_name", "homelab-collector"),
                        GIT_AUTHOR_EMAIL=cfg.get("git.author_email", "collector@example.invalid"))
        # repo dir on a share/ACL dataset may not show as owned by our uid: git's "dubious ownership" check would refuse it
        self.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*")
        self.env["GIT_COMMITTER_NAME"], self.env["GIT_COMMITTER_EMAIL"] = self.env["GIT_AUTHOR_NAME"], self.env["GIT_AUTHOR_EMAIL"]
        if key:
            fd, self.keyfile = tempfile.mkstemp(prefix="deploykey-")
            with os.fdopen(fd, "w") as f:  # mkstemp = 0600; ssh refuses group/world-readable keys
                f.write(key.strip() + "\n")
            self.env["GIT_SSH_COMMAND"] = (f"ssh -i {self.keyfile} -o IdentitiesOnly=yes -o BatchMode=yes "
                                           f"-o UserKnownHostsFile={state / 'known_hosts'} -o StrictHostKeyChecking=accept-new")

    def git(self, *a, check=True):
        r = subprocess.run(["git", "-C", str(self.dir), *a], capture_output=True, text=True, env=self.env, timeout=300,
                           check=False)
        if check and r.returncode != 0:
            raise RuntimeError(f"git {a[0]} failed: {r.stderr.strip()[:200]}")
        return r

    def sync(self):
        if not (self.dir / ".git").exists():
            self.dir.mkdir(parents=True, exist_ok=True)
            r = subprocess.run(["git", "clone", "-q", "-b", self.branch, self.url, str(self.dir)], capture_output=True,
                               text=True, env=self.env, timeout=600, check=False)
            if r.returncode != 0:
                raise RuntimeError(f"git clone failed: {r.stderr.strip()[:200]}")
        else:
            self.git("pull", "-q", "--rebase", "origin", self.branch)

    def commit_files(self, files, message):
        """files: {repo-relative path: text}. Writes, commits only those paths, pushes (one rebase retry). -> short sha"""
        for rel, text in files.items():
            p = self.dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.git("add", "--", *files)
        if not self.git("diff", "--cached", "--quiet", check=False).returncode:
            return ""  # nothing changed
        self.git("commit", "-q", "-m", message)
        if self.git("push", "-q", "origin", f"HEAD:{self.branch}", check=False).returncode:
            self.git("pull", "-q", "--rebase", "origin", self.branch)
            self.git("push", "-q", "origin", f"HEAD:{self.branch}")
        return self.git("rev-parse", "--short", "HEAD").stdout.strip()

    def log_grep(self, pattern, since="7 days ago"):
        return self.git("log", f"--since={since}", f"--grep={pattern}", "--format=%h %ad %s", "--date=short",
                        check=False).stdout.strip().splitlines()

    def close(self):
        if getattr(self, "keyfile", None):
            Path(self.keyfile).unlink(missing_ok=True)
