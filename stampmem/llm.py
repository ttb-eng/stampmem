# -*- coding: utf-8 -*-


import os
import json
from abc import ABC, abstractmethod

try:
    from openai import OpenAI
except ImportError:
    OpenAI = None

# ============================================================
# 1. 抽象接口
# ============================================================
class LLMProvider(ABC):
    """所有大模型 Provider 必须实现的接口"""

    @abstractmethod
    def chat(self, messages: list, temperature: float = 0.3) -> str:
        """输入 messages，返回模型的文本回复"""
        raise NotImplementedError


# ============================================================
# 2. OpenAI 兼容 Provider（适配 DeepSeek / OpenAI / 通义 / 智谱 ...）
# ============================================================
class OpenAICompatProvider(LLMProvider):
    """
    适配所有 OpenAI 兼容接口的通用 Provider。
    换模型只需改 base_url + model 即可。

    设计原则（库不碰 env）：
      - api_key 必须由【调用方】显式传入，库自己不去读环境变量/.env
      - 读 .env 是【应用层】的职责，不是库的职责
    """

    def __init__(self, api_key: str, base_url: str = None,
                 model: str = "deepseek-chat"):
        if OpenAI is None:
            raise ImportError("请先安装 openai：pip install openai")

        if not api_key:
            raise ValueError(
                "必须显式传入 api_key。库不会自动读环境变量/.env，"
                "请由应用层读取后传入。"
            )

        self.api_key = api_key
        self.base_url = base_url or "https://api.deepseek.com"
        self.model = model
        self.client = OpenAI(api_key=self.api_key, base_url=self.base_url)

    def chat(self, messages: list, temperature: float = 0.3) -> str:
        """发一次对话请求，返回模型回复的纯文本（已 strip）。

        messages 采用 OpenAI 格式：[{"role": "user", "content": "..."}]。
        网络异常与限流会原样抛出，由调用方决定重试策略 —— 库不替你做重试。
        """
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=temperature,
        )
        return resp.choices[0].message.content.strip()


# ============================================================
# 3. 应用层辅助函数：从 .env / 环境变量读 key（给用户用，不是库内部用）
# ============================================================
def load_api_key(env_key_name: str = "DEEPSEEK_API_KEY", env_file: str = None) -> str:
    """
    供【应用层】使用的辅助函数：从环境变量或 .env 文件读 API Key。
    注意：这是给"调用库的人"用的，库内部不会自动调用它。
    """
    # 1. 环境变量
    key = os.environ.get(env_key_name)
    if key:
        return key

    # 2. 尝试读取 .env 文件
    try:
        from dotenv import load_dotenv
        load_dotenv(env_file)  # 加载 .env
        key = os.environ.get(env_key_name)
        if key:
            return key
    except ImportError:
        pass

    return ""


# ============================================================
# 4. 记忆状态判断（只依赖抽象接口，不绑死具体模型）
# ============================================================
class LLMJudge:
    """Optional adapter for host-provided messages and model responses."""

    def __init__(self, provider: LLMProvider, *, judge_messages=None, conflict_messages=None):
        self.provider = provider
        self.judge_messages = judge_messages
        self.conflict_messages = conflict_messages

    def _request(self, build_messages, inputs, fallback, text_field):
        if build_messages is None:
            return fallback
        content = self.provider.chat(messages=build_messages(*inputs), temperature=0.3)
        if content.startswith("```"):
            content = content.strip("`")
            if content.startswith("json"):
                content = content[4:]
        try:
            response = json.loads(content)
        except json.JSONDecodeError:
            response = None
        if isinstance(response, dict):
            return response
        return {**fallback, text_field: content}

    def judge(self, memory_text: str, created_at: str, current_text: str) -> dict:
        return self._request(
            self.judge_messages, (memory_text, created_at, current_text),
            {"status": "uncertain", "reply": ""}, "reply",
        )

    def detect_conflict(self, old_memory: str, new_memory: str) -> dict:
        return self._request(
            self.conflict_messages, (old_memory, new_memory),
            {"is_conflict": True, "action": "ask", "reason": "No host conflict policy configured."},
            "reason",
        )
