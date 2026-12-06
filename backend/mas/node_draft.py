"""Persistent, per-node edits. Only final stage publication writes shared files."""

import json
import re
from pathlib import Path
from .config import DomainError
from .files import root_for
from .security import digest, safe_path


class NodeDraft:
    def __init__(self, runner, record, resources):
        self.runner = runner
        self.record = record
        self.resources = resources
        data = record["data"]
        rework_of = data.get("rework_of")
        identity = (
            [record["parent_id"], data["member_of"], data.get("team_slot", "")]
            if data.get("member_of")
            else None
        )
        if rework_of and not data["definition"].get("draft_from_frozen_candidate"):
            original = runner.store.get(rework_of)
            key = (
                (original["data"].get("session_id") if original else None)
                or data.get("session_id")
                or rework_of
            )
        elif identity:
            key = "session-" + digest(json.dumps(identity))[:24]
        else:
            key = record["id"]
        self.path = runner.root / ".node-drafts" / (key + ".json")
        self.state = (
            json.loads(self.path.read_text(encoding="utf-8"))
            if self.path.is_file()
            else {"revision": 0, "files": {}, "last_check": None}
        )
        for name in self.files:
            self.index(name)
        self.index_log()

    @property
    def files(self):
        return self.state["files"]

    def index(self, name):
        self.resources.add(
            "file:" + name,
            name,
            lambda: self.files[name],
            checkpoint=self.state["revision"],
        )

    def index_log(self):
        last = self.state.get("last_check") or {}
        if last.get("log"):

            def tail():
                path = safe_path(root_for(self.runner.project), last["log"])
                with path.open("rb") as stream:
                    stream.seek(max(0, path.stat().st_size - 48000))
                    return stream.read(48000).decode("utf-8", errors="replace")

            self.resources.add("log:draft", "最近草稿试跑日志（末尾）", tail)
        else:
            self.resources.items.pop("log:draft", None)

    def failure_locations(self):
        check = self.state.get("last_check") or {}
        if check.get("passed") is not False or not check.get("log"):
            return []
        frames = re.findall(
            r'^\s*File "([^"\r\n]+)", line (\d{1,7})(?:, in ([^\r\n]+))?',
            check.get("excerpt", "")[-6000:],
            re.MULTILINE,
        )
        locations = []
        used = set()
        root = self.runner.root.resolve()
        for filename, number, symbol in reversed(frames):
            try:
                path = Path(filename).relative_to(root)
            except ValueError:
                continue
            if len(path.parts) < 2 or not path.parts[0].startswith(".development-"):
                continue
            name = Path(*path.parts[1:]).as_posix()
            if name not in self.files or name in used:
                continue
            lines = self.files[name].splitlines()
            line = int(number)
            if not 1 <= line <= len(lines):
                continue
            used.add(name)
            start, end = max(1, line - 5), min(len(lines), line + 5)
            locations.append({
                "ref": "file:" + name,
                "failure_line": line,
                "symbol_in_trace": symbol[:100],
                "start_line": start,
                "end_line": end,
                "source_excerpt": "\n".join(lines[start - 1:end])[:1000],
            })
            if len(locations) == 3:
                break
        return locations

    def save(self, state):
        self.path.parent.mkdir(exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.path)
        self.state = state
        for name in self.files:
            self.index(name)
        self.index_log()
        current = self.runner.store.get(self.record["id"])["data"]
        handoff = current.get("checkpoint_handoff")
        updates = {"draft_checkpoint": self.status()}
        if handoff and handoff.get("draft_revision") != self.state["revision"]:
            updates["checkpoint_handoff"] = None
        self.runner.store.patch(self.record["id"], updates)

    def status(self):
        return {
            "revision": self.state["revision"],
            "paths": sorted(self.files),
            "last_check": self.state["last_check"],
        }

    def edit(self, request):
        if not isinstance(request, dict):
            raise DomainError("草稿修改须提供文件或精确替换")
        files = request.get("files", {})
        replacements = request.get("replace", [])
        if (
            not isinstance(files, dict)
            or not isinstance(replacements, list)
            or len(files) + len(replacements) > 20
            or not (files or replacements)
        ):
            raise DomainError("每次草稿操作须包含 1 至 20 项文件修改")
        updated = {**self.files, **files}
        for patch in replacements:
            if not isinstance(patch, dict):
                raise DomainError("替换操作须为对象")
            path, old, new = (patch.get(key) for key in ("path", "old", "new"))
            if not all(isinstance(item, str) for item in (path, old, new)) or not old:
                raise DomainError("替换须提供路径、非空旧文本和新文本")
            if path not in updated:
                target = safe_path(self.runner.work, path)
                if not target.is_file() or target.stat().st_size > 500000:
                    raise DomainError("待替换文件不存在或过大")
                updated[path] = target.read_text(encoding="utf-8")
            source = updated[path]
            if not isinstance(source, str):
                raise DomainError("待替换文件的正文无效")
            if "\r\n" not in source:
                old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
            elif "\n" not in source.replace("\r\n", ""):
                old = old.replace("\r\n", "\n").replace("\n", "\r\n")
                new = new.replace("\r\n", "\n").replace("\n", "\r\n")
            if source.count(old) != 1:
                raise DomainError("旧文本须在当前版本中唯一匹配，请重新读取文件")
            if patch.get("sha256") and patch["sha256"] != digest(source):
                raise DomainError("文件版本已变化，请重新读取文件")
            updated[path] = source.replace(old, new, 1)
        self.runner.validate_draft_files(self.record["data"]["definition"], updated)
        if sum(len(text.encode("utf-8")) for text in updated.values()) > 8_000_000:
            raise DomainError("节点草稿总量超出 8 MB")
        def changed(path, text):
            if path in self.files:
                return self.files[path] != text
            target = safe_path(self.runner.work, path)
            if not target.is_file():
                return True
            return target.read_text(encoding="utf-8") != text

        if not any(changed(path, text) for path, text in updated.items()):
            raise DomainError("草稿修改没有内容变化，未保存新版本")
        self.save(
            {
                "revision": self.state["revision"] + 1,
                "files": updated,
                "last_check": None,
            }
        )
        return self.status()

    def record_check(self, result):
        fields = {
            "passed",
            "error",
            "log",
            "excerpt",
            "action",
            "exit_codes",
            "log_truncated",
        }
        self.save(
            {
                **self.state,
                "last_check": {
                    key: value for key, value in result.items() if key in fields
                },
            }
        )

    async def tool(self, request):
        try:
            if isinstance(request, dict) and request.get("action") == "edit":
                return self.edit(request)
            if isinstance(request, dict) and request.get("action") == "run":
                if set(request) - {"action", "check", "target"}:
                    raise DomainError(
                        '草稿 run 不接受 command 或其他额外参数，未执行检查。'
                        '请用 {"action":"run","check":"short"} 运行已配置短测，'
                        '或指定 check=syntax/regression；不会执行任意命令。'
                    )
                return await self.runner.check_development_draft(
                    self.record,
                    {
                        "action": request.get("check", "regression"),
                        "target": request.get("target"),
                        "files": self.files,
                    },
                    checkpoint=True,
                    on_result=self.record_check,
                )
            if request == {"action": "status"}:
                return self.status()
            raise DomainError("草稿工具支持 edit、run、status")
        except (DomainError, OSError, UnicodeError) as error:
            return {"error": str(error)}
