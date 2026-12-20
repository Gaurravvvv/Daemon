import { execFileSync } from "node:child_process";
import path from "node:path";

const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");
const PYTHON_BIN =
  process.platform === "win32"
    ? path.join(REPO_ROOT, "venv", "Scripts", "python.exe")
    : path.join(REPO_ROOT, "venv", "bin", "python");

export interface SeededE2EUser {
  userId: string;
  email: string;
  password: string;
}

export function createSeededE2EUser(): SeededE2EUser {
  const script = `
import json, os, sys, uuid
from datetime import datetime, timezone
from pathlib import Path
from pymongo import MongoClient

root = Path(${JSON.stringify(REPO_ROOT)})
sys.path.insert(0, str(root / "orchestrator"))
from core.config import get_settings
from core.security import hash_password

settings = get_settings()
run_id = uuid.uuid4().hex[:10]
user_id = f"usr-e2e-{run_id}"
email = f"e2e-{run_id}@example.com"
password = f"E2ePass!{run_id}"
now_iso = datetime.now(timezone.utc).isoformat()

client = MongoClient(settings.effective_mongo_uri, serverSelectionTimeoutMS=5000)
try:
    client[settings.mongo_db_name].users.insert_one({
        "user_id": user_id,
        "first_name": "Playwright",
        "last_name": "Runner",
        "email": email,
        "password_hash": hash_password(password),
        "email_verified": True,
        "auth_providers": ["local"],
        "google_id": None,
        "avatar_url": None,
        "default_role": "orchestrator",
        "default_pool_id": "public_pool",
        "created_at": now_iso,
        "updated_at": now_iso,
    })
finally:
    client.close()

print(json.dumps({"userId": user_id, "email": email, "password": password}))
`;
  const raw = execFileSync(PYTHON_BIN, ["-c", script], {
    cwd: REPO_ROOT,
    encoding: "utf-8",
  }).trim();
  return JSON.parse(raw) as SeededE2EUser;
}

export function deleteSeededE2EUser(userId: string): void {
  const script = `
import sys
from pathlib import Path
from pymongo import MongoClient

root = Path(${JSON.stringify(REPO_ROOT)})
sys.path.insert(0, str(root / "orchestrator"))
from core.config import get_settings

settings = get_settings()
client = MongoClient(settings.effective_mongo_uri, serverSelectionTimeoutMS=5000)
try:
    client[settings.mongo_db_name].users.delete_many({"user_id": ${JSON.stringify(userId)}})
finally:
    client.close()
`;
  execFileSync(PYTHON_BIN, ["-c", script], {
    cwd: REPO_ROOT,
    encoding: "utf-8",
  });
}
