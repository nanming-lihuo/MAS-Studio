"""Persistent, per-node edits. Only final stage publication writes shared files."""

import json
import re
from pathlib import Path
from .config import DomainError
from .files import normalize_newlines, root_for
from .security import digest, safe_path
from .store import now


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
        temporary.write_bytes(json.dumps(state, ensure_ascii=False).encode("utf-8"))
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
            "last_edit_receipt": self.state.get("last_edit_receipt"),
            "last_check_receipt": self.state.get("last_check_receipt"),
        }

    def receipt(self, revision, files):
        return {
            "node_id": self.record["id"],
            "role": self.record["data"]["definition"].get("kind"),
            "at": now(),
            "revision": revision,
            "draft_sha256": digest(json.dumps(files, ensure_ascii=False, sort_keys=True,
                                               separators=(",", ":"))),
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
        # Canonical LF inside drafts: never let a CRLF model response create a
        # second byte representation of the same text.
        files = {path: normalize_newlines(content) for path, content in files.items()}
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

        changed_paths = sorted(path for path, text in updated.items() if changed(path, text))
        if not changed_paths:
            raise DomainError("草稿修改没有内容变化，未保存新版本")
        revision = self.state["revision"] + 1
        receipt = {**self.receipt(revision, updated), "changed_paths": changed_paths}
        self.save({
            "revision": revision, "files": updated, "last_check": None,
            "last_edit_receipt": receipt,
        })
        self.runner.store.event(self.record["parent_id"], "draft.edit_receipt", receipt,
                                self.record["id"])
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
        workspace_sha256 = result.get("checked_workspace_hash")
        receipt = None
        if workspace_sha256 and type(result.get("passed")) is bool:
            receipt = {
                **self.receipt(self.state["revision"], self.files),
                "workspace_sha256": workspace_sha256,
                "check": result.get("action"), "passed": result["passed"],
            }
        self.save(
            {
                **self.state,
                "last_check_receipt": receipt,
                "last_check": {
                    key: value for key, value in result.items() if key in fields
                },
            }
        )

        if receipt is not None:
            self.runner.store.event(self.record["parent_id"], "draft.check_receipt", receipt,
                                    self.record["id"])

    def _current_text(self, path):
        """Text the next draft run would actually stage for ``path``."""
        if path in self.files:
            return self.files[path]
        try:
            target = safe_path(self.runner.work, path)
        except DomainError:
            return None
        if not target.is_file():
            return None
        try:
            return target.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return None

    def _inline_mismatches(self, files):
        """Paths whose inline text differs from the saved draft or workspace.

        ``draft.run`` only reads the current draft. Inline ``files`` copied from
        a resource-level check are tolerated when they already equal the draft,
        but they are never applied here: a differing entry means the caller
        meant to edit first, and the edit must go through ``draft.edit`` so it
        keeps its revision and receipt.
        """
        mismatched = []
        for path, text in files.items():
            if not isinstance(path, str) or not isinstance(text, str):
                mismatched.append(str(path))
                continue
            current = self._current_text(path)
            if current is None or normalize_newlines(text) != normalize_newlines(current):
                mismatched.append(path)
        return sorted(set(mismatched))

    async def tool(self, request):
        try:
            if isinstance(request, dict) and request.get("action") == "edit":
                return self.edit(request)
            if isinstance(request, dict) and request.get("action") == "run":
                if set(request) - {"action", "check", "target", "files"}:
                    raise DomainError(
                        '草稿 run 不接受 command 或其他额外参数，未执行检查。'
                        '请用 {"action":"run","check":"short"} 运行已配置短测，'
                        '或指定 check=syntax/regression；不会执行任意命令。'
                    )
                inline = request.get("files")
                if inline is not None:
                    if not isinstance(inline, dict):
                        raise DomainError(
                            "草稿 run 的 files 须为路径到正文的对象；未执行检查。"
                        )
                    mismatched = self._inline_mismatches(inline)
                    if mismatched:
                        shown = "、".join(mismatched[:8])
                        more = f" 等 {len(mismatched)} 个路径" if len(mismatched) > 8 else ""
                        raise DomainError(
                            "草稿 run 只检查已保存的草稿，不会应用内联 files 修改，未执行检查。"
                            f"以下路径的内联正文与当前草稿或工作区不一致：{shown}{more}。"
                            '请先用 {"action":"edit","files":{...}} 或 replace 保存这些修改，'
                            "再运行 draft run 检查。"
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
