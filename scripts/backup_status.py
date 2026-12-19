#!/usr/bin/env python3
import argparse
import json
import os
from datetime import datetime
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("root")
p.add_argument("--kind", choices=["push", "drill"], required=True)
p.add_argument("--ok", choices=["0", "1"], required=True)
p.add_argument("--target-configured", choices=["0", "1"], default=None)
p.add_argument("--reason", default="")
args = p.parse_args()

path = Path(args.root) / "data" / "ops" / "backup_status.json"
data = {}
if path.exists():
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        data = {}
now = datetime.now().astimezone().isoformat(timespec="seconds")
if args.kind == "push":
    data["last_push_ts"] = now
    data["last_push_ok"] = args.ok == "1"
    if args.target_configured is not None:
        data["target_configured"] = args.target_configured == "1"
    data["reason"] = args.reason or None
else:
    data["last_restore_drill_ts"] = now
    data["last_restore_drill_ok"] = args.ok == "1"
    data["reason"] = args.reason or None
if "history_7d" not in data or not isinstance(data["history_7d"], list):
    data["history_7d"] = []
path.parent.mkdir(parents=True, exist_ok=True)
tmp = path.with_name(path.name + ".tmp")
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(data, fh, indent=1, sort_keys=True)
    fh.flush()
    os.fsync(fh.fileno())
os.replace(tmp, path)
