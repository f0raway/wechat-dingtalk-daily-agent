from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class PipelineStep:
    key: str
    title: str
    description: str


PIPELINE_STEPS: list[PipelineStep] = [
    PipelineStep("preflight", "启动与配置检查", "加载配置、初始化日志、确认工作日与互斥锁。"),
    PipelineStep("load_profile", "读取个人画像", "读取 profile.yaml，让 AI 知道岗位、项目、日报风格和隐私规则。"),
    PipelineStep("read_wechat_messages", "读取微信聊天", "定位明文或 SQLCipher 微信数据库，只读提取配置时间窗口内的群聊和私聊消息。"),
    PipelineStep("save_raw_context", "保存原始上下文", "把未分类过滤的聊天内容写入 runtime/context，方便排查数据源。"),
    PipelineStep("classify_sessions", "增量刷新会话分类", "只处理本次时间窗口内活跃的会话；保留已有非空分类。"),
    PipelineStep("filter_ai_context", "筛选 AI 上下文", "按会话分类和配置过滤掉不应进入日报的消息。"),
    PipelineStep("save_ai_context", "保存 AI 上下文", "保存实际交给 AI 的聊天内容。"),
    PipelineStep("generate_draft", "生成日报初稿", "结合个人画像和微信上下文生成钉钉日报草稿。"),
    PipelineStep("request_review", "发送/等待确认", "通过文件模式或 OpenClaw 命令把初稿发给你确认。"),
    PipelineStep("revise_from_feedback", "按反馈修改", "如果你提出修改意见，AI 会重写草稿并再次等待确认。"),
    PipelineStep("save_final_report", "保存最终稿", "确认后保存最终日报 Markdown 文件。"),
    PipelineStep("send_dingtalk", "发送钉钉日报", "mode=disabled 时跳过；启用后调用配置的钉钉 CLI。"),
    PipelineStep("update_state", "更新运行状态", "记录本次运行日期、最终稿路径和完成状态。"),
]


def pipeline_plan() -> list[dict[str, str]]:
    return [step.__dict__.copy() for step in PIPELINE_STEPS]


def load_pipeline_status(path: str | os.PathLike[str]) -> dict[str, Any]:
    target = Path(path)
    if not target.exists():
        return {}
    return json.loads(target.read_text(encoding="utf-8"))


class PipelineTracker:
    def __init__(self, status_file: str | os.PathLike[str], *, mode: str) -> None:
        self.status_file = Path(status_file)
        self.run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        self.mode = mode
        self.started_at = _now()
        self.steps: dict[str, dict[str, Any]] = {
            item.key: {
                "key": item.key,
                "title": item.title,
                "description": item.description,
                "status": "pending",
            }
            for item in PIPELINE_STEPS
        }
        self.artifacts: dict[str, str] = {}
        self.current_step: str | None = None
        self.status = "running"
        self.message = "pipeline started"
        self.write()

    def start(self, key: str, message: str = "") -> None:
        self._set_step(key, "running", message)

    def complete(self, key: str, message: str = "", **artifacts: str | os.PathLike[str] | None) -> None:
        self._set_step(key, "completed", message)
        self.add_artifacts(**artifacts)

    def skip(self, key: str, message: str = "") -> None:
        self._set_step(key, "skipped", message)

    def fail(self, key: str | None, error: BaseException) -> None:
        self.status = "failed"
        self.current_step = key or self.current_step
        self.message = f"{type(error).__name__}: {error}"
        if key and key in self.steps:
            self.steps[key]["status"] = "failed"
            self.steps[key]["finished_at"] = _now()
            self.steps[key]["message"] = self.message
        logging.exception("pipeline failed at %s", key or self.current_step or "unknown")
        self.write()

    def done(self, message: str = "pipeline completed") -> None:
        self.status = "completed"
        self.current_step = None
        self.message = message
        self.write()
        logging.info("pipeline completed: %s", self.run_id)

    def add_artifacts(self, **artifacts: str | os.PathLike[str] | None) -> None:
        changed = False
        for name, value in artifacts.items():
            if value is None:
                continue
            self.artifacts[name] = str(value)
            changed = True
        if changed:
            self.write()

    def write_message(self, message: str) -> None:
        self.message = message
        self.write()
        logging.info("pipeline: %s", message)

    def _set_step(self, key: str, status: str, message: str) -> None:
        if key not in self.steps:
            raise KeyError(f"unknown pipeline step: {key}")
        now = _now()
        step = self.steps[key]
        step["status"] = status
        if status == "running":
            self.status = "running"
            step["started_at"] = step.get("started_at", now)
            self.current_step = key
        elif status in {"completed", "skipped", "failed"}:
            step["finished_at"] = now
            if self.current_step == key:
                self.current_step = None
        if message:
            step["message"] = message
            self.message = message
        self.write()
        logging.info("pipeline step %s %s: %s", key, status, message)

    def write(self) -> None:
        self.status_file.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "run_id": self.run_id,
            "mode": self.mode,
            "status": self.status,
            "current_step": self.current_step,
            "message": self.message,
            "started_at": self.started_at,
            "updated_at": _now(),
            "pid": os.getpid(),
            "steps": list(self.steps.values()),
            "artifacts": self.artifacts,
        }
        tmp = self.status_file.with_name(f"{self.status_file.name}.{os.getpid()}.{self.run_id}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        for attempt in range(5):
            try:
                tmp.replace(self.status_file)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
