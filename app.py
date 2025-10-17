# app.py
import os
import re
import json
import uuid
import base64
import shutil
import time
import tempfile
import subprocess
from pathlib import Path
from typing import Dict, Any, List
from flask import Flask, request, jsonify, abort
import requests

# CONFIG (set these in env)
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")  # required
GITHUB_USER = os.environ.get("GITHUB_USER")    # required (username/org)
GITHUB_API = "https://api.github.com"
# Optional: path to git executable (default 'git')
GIT_BIN = os.environ.get("GIT_BIN", "git")

# in-memory allowlist for secrets for demo - replace with DB in prod
ALLOWED_SECRETS = set(os.environ.get("ALLOWED_SECRETS", "").split(",")) if os.environ.get("ALLOWED_SECRETS") else set()

app = Flask(__name__)

# ---------- Helpers ----------
def verify_secret(secret: str) -> bool:
    # For production replace with DB lookup / hashed secret
    if not secret:
        return False
    return secret in ALLOWED_SECRETS

def parse_data_uri(uri: str):
    # returns (mime, data_bytes)
    m = re.match(r'data:(.?);base64,(.)', uri)
    if not m:
        raise ValueError("Invalid data URI")
    mime = m.group(1)
    b64 = m.group(2)
    return mime, base64.b64decode(b64)

def write_attachments(attachments: List[Dict[str, str]], dest: Path):
    saved = []
    for a in attachments:
        name = a.get("name")
        url = a.get("url")
        if name is None or url is None:
            continue
        mime, data = parse_data_uri(url)
        out = dest / name
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as f:
            f.write(data)
        saved.append(str(out))
    return saved

def safe_repo_name(task: str) -> str:
    # create a unique repo name based on task + random suffix
    base = re.sub(r'[^a-zA-Z0-9_.-]', '-', task)[:50]
    return f"{base}-{uuid.uuid4().hex[:6]}".lower()

def run_cmd(cmd, cwd=None, check=True):
    print("RUN:", " ".join(cmd), "CWD:", cwd)
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0 and check:
        print("STDOUT:", p.stdout)
        print("STDERR:", p.stderr)
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{p.stderr}")
    return p.stdout.strip()

# ---------- LLM hook ----------
def llm_generate_app(brief: str, attachments_dir: Path, out_dir: Path):
    """
    Replace this function with actual LLM-assisted generation (call OpenAI/Anthropic API).
    For now it builds a simple static web page that:
      - loads an image from ?url=... (if brief mentions captcha)
      - shows an element #solved where the solver text would go
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    index_html = f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>LLM Deployed App</title>
</head>
<body>
  <h1>LLM Deployment Demo</h1>
  <div id="instructions">Brief: {brief}</div>

  <!-- Example: display image from ?url=... -->
  <div>
    <img id="target-img" alt="target" style="max-width: 400px;" />
  </div>

  <div id="solved">Solved: <span id="solved-text">[Not solved]</span></div>

  <script>
    function qs(param) {{
      const url = new URL(location.href);
      return url.searchParams.get(param);
    }}
    const u = qs('url');
    if(u) {{
      document.getElementById('target-img').src = u;
    }} else {{
      // If sample attachment exists, load it
      const samples = {json.dumps([p.name for p in attachments_dir.iterdir()])};
      if(samples.length>0) {{
        document.getElementById('target-img').src = samples[0];
      }}
    }}
  </script>
</body>
</html>
"""
    (out_dir / "index.html").write_text(index_html, encoding="utf-8")

    # README
    readme = f"# LLM-Generated App\n\nBrief: {brief}\n\nOpen index.html. The page accepts ?url=... to load an image.\n\n"
    (out_dir / "README.md").write_text(readme, encoding="utf-8")

    # MIT license
    mit = get_mit_license_text()
    (out_dir / "LICENSE").write_text(mit, encoding="utf-8")

def get_mit_license_text():
    return """MIT License

Copyright (c) {year}

Permission is hereby granted, free of charge, to any person obtaining a copy...
""".replace("{year}", str(time.gmtime().tm_year))


def create_github_repo_and_push(local_dir: Path, repo_name: str, commit_message="initial commit"):
    """
    Creates a public repo under GITHUB_USER and pushes contents.
    Approach: Use GitHub API to create empty repo, then local git to push.
    """
    assert GITHUB_TOKEN and GITHUB_USER, "GITHUB_TOKEN and GITHUB_USER must be set"

    # 1) create repo via API
    url = f"{GITHUB_API}/user/repos"
    headers = {"Authorization": f"token {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
    payload = {"name": repo_name, "private": False, "auto_init": False}
    r = requests.post(url, headers=headers, json=payload)
    if r.status_code not in (201,):
        raise RuntimeError(f"Failed to create repo: {r.status_code} {r.text}")

    # 2) init local git and push
    run_cmd([GIT_BIN, "init"], cwd=str(local_dir))

    # FIX: Set identity before committing
    run_cmd([GIT_BIN, "config", "user.email", f"{GITHUB_USER}@users.noreply.github.com"], cwd=str(local_dir))
    run_cmd([GIT_BIN, "config", "user.name", GITHUB_USER], cwd=str(local_dir))

    run_cmd([GIT_BIN, "add", "."], cwd=str(local_dir))
    run_cmd([GIT_BIN, "commit", "-m", commit_message], cwd=str(local_dir))
    remote_url = f"https://{GITHUB_USER}:{GITHUB_TOKEN}@github.com/{GITHUB_USER}/{repo_name}.git"
    run_cmd([GIT_BIN, "remote", "add", "origin", remote_url], cwd=str(local_dir))
    run_cmd([GIT_BIN, "branch", "-M", "main"], cwd=str(local_dir))
    run_cmd([GIT_BIN, "push", "-u", "origin", "main"], cwd=str(local_dir))
    return f"https://github.com/{GITHUB_USER}/{repo_name}", get_latest_commit_sha(local_dir)

def get_latest_commit_sha(local_dir: Path):
    sha = run_cmd([GIT_BIN, "rev-parse", "HEAD"], cwd=str(local_dir))
    return sha.strip()

def enable_github_pages(repo_name: str):
    # GitHub API to enable Pages - set to use main branch root
    url = f"{GITHUB_API}/repos/{GITHUB_USER}/{repo_name}/pages"
    headers = {"Authorization": f"token {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
    payload = {"source": {"branch": "main", "path": "/"}}  # API v3 simplified body
    # Note: older APIs may differ; we attempt create/update
    r = requests.post(url, headers=headers, json=payload)
    if r.status_code not in (201, 204):
        # try PATCH for update
        r2 = requests.patch(url, headers=headers, json=payload)
        if r2.status_code not in (200,201,204):
            # not fatal but warn
            print("Warning: enable pages API failed:", r.status_code, r.text)
    pages_url = f"https://{GITHUB_USER}.github.io/{repo_name}/"
    return pages_url

def post_with_backoff(url: str, payload: Dict[str, Any], max_attempts=8):
    headers = {"Content-Type": "application/json"}
    attempt = 0
    delay = 1
    while attempt < max_attempts:
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=10)
            if r.status_code == 200:
                return True, r.text
            else:
                print(f"eval post failed status={r.status_code}, body={r.text}")
        except Exception as e:
            print("eval post exception:", e)
        attempt += 1
        time.sleep(delay)
        delay *= 2
    return False, None

# ---------- API endpoints ----------
@app.route("/api-endpoint", methods=["POST"])
def api_endpoint():
    data = request.get_json(force=True)
    if not data:
        return jsonify({"error": "invalid json"}), 400

    email = data.get("email")
    secret = data.get("secret")
    task = data.get("task") or f"task-{uuid.uuid4().hex[:6]}"
    round_idx = int(data.get("round", 1))
    nonce = data.get("nonce")
    brief = data.get("brief", "")
    checks = data.get("checks", [])
    attachments = data.get("attachments", [])

    # verify secret
    if not verify_secret(secret):
        return jsonify({"error": "invalid secret"}), 403

    # immediate 200 response with acknowledgement
    resp_obj = {"status": "accepted", "task": task, "round": round_idx}
    # Fire and handle async-ish operations synchronously here (we must complete within 10 minutes)
    tmpdir = Path(tempfile.mkdtemp(prefix="llm-deploy-"))
    try:
        attachments_dir = tmpdir / "attachments"
        attachments_dir.mkdir(exist_ok=True)
        saved = write_attachments(attachments, attachments_dir)

        # Generate repo contents (LLM hook)
        out_dir = tmpdir / "repo"
        out_dir.mkdir(exist_ok=True)
        # If attachments had sample files, copy them to repo public folder so pages can serve them
        for path in attachments_dir.iterdir():
            shutil.copy(path, out_dir / path.name)

        # LLM-generated contents: replace with actual LLM call
        llm_generate_app(brief=brief, attachments_dir=attachments_dir, out_dir=out_dir)

        # Create unique repo name
        repo_name = safe_repo_name(task)

        # Create Github repo and push
        repo_url, commit_sha = create_github_repo_and_push(out_dir, repo_name)
        # Enable Pages
        pages_url = enable_github_pages(repo_name)

        # Compose evaluation payload
        evaluation_payload = {
            "email": email,
            "task": task,
            "round": round_idx,
            "nonce": nonce,
            "repo_url": repo_url,
            "commit_sha": commit_sha,
            "pages_url": pages_url,
        }

        # Post back to evaluation_url (with backoff)
        eval_url = data.get("evaluation_url")
        if eval_url:
            ok, resp_text = post_with_backoff(eval_url, evaluation_payload)
            if not ok:
                # Report failure but still return 200 to API caller
                resp_obj["evaluation_posted"] = False
                resp_obj["evaluation_error"] = "failed to POST to evaluation_url after retries"
            else:
                resp_obj["evaluation_posted"] = True
        else:
            resp_obj["evaluation_posted"] = False
            resp_obj["evaluation_error"] = "no evaluation_url provided"

        return jsonify(resp_obj), 200
    except Exception as e:
        print("ERROR:", e)
        return jsonify({"error": str(e)}), 500
    finally:
        # cleanup local tmpdir (optionally keep for debugging)
        try:
            shutil.rmtree(str(tmpdir))
        except Exception:
            pass

@app.route("/", methods=["GET"])
def health_check():
    return jsonify({"status": "ok", "message": "App is running"}), 200

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5050))
    app.run(host="0.0.0.0", port=port)