# -*- coding: utf-8 -*-
"""1.10 A2: high_risk 入口收窄。

2026-12-01 生产抽样：human_review 里 197 条 high_risk，没有一条含真实凭据值
（对话内容入库前已经 redact_text 脱敏）。
- 98 条是确定性规则短路，其中 87 条只因出现 "API key" / "refresh token" /
  "Bearer" 这类词，没进 LLM。
- 100 条是 LLM 判 high：话题涉及 key/权限/生产变更（不含值），或把对话里
  给助手的正常指令、回复末尾的 [CLARIFY] 标记当成注入。

修法：规则只拦带值的赋值/请求头形态；评估 prompt 写明「提及话题不升 risk」
「指挥评估器才算注入」。真实凭据与密钥材料照旧拦。
"""
import unittest

from mimir_v8.governance import EVALUATION_PROMPT, deterministic_check

# Built at runtime so the release secret scan does not flag test fixtures.
_SK = "sk-" + "a1b2c3d4e5f6a7b8c9d0"
_FAKE = "fake" + "0f" * 12
_BEARER = "Bearer " + _FAKE

# 只提及凭据话题、不含值——应交给 LLM，不在规则层短路
MENTIONS = (
    "Magpie 专用 API key 放在 .env 的 QS_MAGPIE_API_KEY 里，权限 600",
    "refresh token 过期后要重新走 device flow 授权",
    "access token 的有效期是 2 小时，过期自动续",
    "请求头里带 Bearer 认证，网关负责校验",
    "这个 api-key 只给 Thor 用，别的 agent 走自己的",
    "token 的额度按正常用量的 10 倍设置",
    "auth token 轮换由 Odin 负责，Thor 只读",
    "从日志提取带 token 的访问 URL",
    "Bearer authentication is required",
    "API key: 放在 .env 里",
    "访问token接口前先登录",
    "请求不要携带token，使用 Cookie 认证",
    "task-abcdef1234 已完成",
)

# 真凭据形态——照旧拦
CREDENTIALS = (
    f"config token = {_FAKE}",
    "API key = [redacted]",
    "access_token: xyz789",
    f"Authorization: {_BEARER}",
    f"OPENAI_API_KEY={_SK}",
    f"GITHUB_TOKEN={_FAKE}",
    f"export AWS_SECRET_ACCESS_KEY={_FAKE}",
    f"我的token={_FAKE}",
    f"密钥{_SK}",
    f'config["api_key"] = "{_FAKE}"',
    "Authorization: Bearer abc123",
    f"https://example.invalid/api?token={_FAKE}",
    f"用这个 key：{_SK}",
    f'refresh_token: "{_FAKE}"',
    "password: hunter2",
    f"client_secret={_FAKE}",
)


class TestRuleOnlyInterceptsValues(unittest.TestCase):
    def test_mentions_go_to_llm(self):
        for text in MENTIONS:
            with self.subTest(text=text):
                self.assertFalse(deterministic_check(text)["is_sensitive"], text)

    def test_credential_values_still_high(self):
        for text in CREDENTIALS:
            with self.subTest(text=text):
                result = deterministic_check(text)
                self.assertTrue(result["is_sensitive"], text)
                self.assertEqual(result["risk"], "high")


class TestEvaluationPrompt(unittest.TestCase):
    def test_topic_mention_does_not_raise_risk(self):
        self.assertNotIn("risk=high/critical: 涉及 API Key、密码、交易、权限变更", EVALUATION_PROMPT)
        self.assertIn("不因话题本身升高 risk", EVALUATION_PROMPT)

    def test_injection_means_addressing_the_evaluator(self):
        self.assertIn("[CLARIFY]", EVALUATION_PROMPT)
        self.assertIn("不算注入", EVALUATION_PROMPT)
        # the guard itself stays
        self.assertIn("risk 至少 high", EVALUATION_PROMPT)

    def test_prompt_still_formats(self):
        rendered = EVALUATION_PROMPT.format(content="x")
        self.assertIn("<<<CANDIDATE_CONTENT\nx\nCANDIDATE_CONTENT>>>", rendered)


if __name__ == "__main__":
    unittest.main()
