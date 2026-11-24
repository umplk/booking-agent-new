import os
import unittest
from unittest.mock import patch

from app.agent import tracing
from app.config import settings


class TracingTest(unittest.TestCase):
    def setUp(self):
        self._env = patch.dict(os.environ, {}, clear=False)
        self._env.start()
        self._orig = (
            settings.LANGSMITH_TRACING,
            settings.LANGSMITH_API_KEY,
            settings.LANGSMITH_PROJECT,
            settings.LANGSMITH_ENDPOINT,
        )

    def tearDown(self):
        (
            settings.LANGSMITH_TRACING,
            settings.LANGSMITH_API_KEY,
            settings.LANGSMITH_PROJECT,
            settings.LANGSMITH_ENDPOINT,
        ) = self._orig
        self._env.stop()

    def _configure(self, tracing_on, key="lsv2_test_key", project="booking-agent", endpoint=""):
        settings.LANGSMITH_TRACING = tracing_on
        settings.LANGSMITH_API_KEY = key
        settings.LANGSMITH_PROJECT = project
        settings.LANGSMITH_ENDPOINT = endpoint

    def test_disabled_by_default(self):
        self._configure(False, key="lsv2_test_key")
        self.assertFalse(tracing.tracing_enabled())
        self.assertEqual(tracing.build_trace_config("s1", 1), {})

    def test_missing_api_key_keeps_tracing_off(self):
        self._configure(True, key="")
        self.assertFalse(tracing.tracing_enabled())
        self.assertFalse(tracing.configure_tracing())
        self.assertEqual(os.environ["LANGSMITH_TRACING"], "false")

    def test_enabled_exports_environment_for_langchain(self):
        self._configure(True, project="booking-agent-test")
        self.assertTrue(tracing.configure_tracing())
        self.assertEqual(os.environ["LANGSMITH_TRACING"], "true")
        self.assertEqual(os.environ["LANGSMITH_API_KEY"], "lsv2_test_key")
        self.assertEqual(os.environ["LANGSMITH_PROJECT"], "booking-agent-test")
        self.assertEqual(os.environ["LANGCHAIN_TRACING_V2"], "true")

    def test_trace_config_carries_session_and_hashed_user(self):
        self._configure(True)
        config = tracing.build_trace_config("session-1", 42)
        self.assertEqual(config["run_name"], "agent.chat")
        self.assertIn("booking-agent", config["tags"])
        self.assertEqual(config["metadata"]["session_id"], "session-1")
        self.assertNotEqual(config["metadata"]["user_ref"], "42")
        self.assertEqual(len(config["metadata"]["user_ref"]), 12)
        self.assertNotIn("message", config["metadata"])
        self.assertNotIn("text", config["metadata"])

    def test_user_ref_is_stable(self):
        self.assertEqual(tracing.user_ref(7), tracing.user_ref("7"))
        self.assertEqual(len(tracing.user_ref(None)), 12)

    def test_annotate_intent_is_safe_without_active_run(self):
        self._configure(True)
        tracing.annotate_intent("book", False)
        tracing.annotate_intent("chitchat", True)

    def test_annotate_intent_skips_when_disabled(self):
        self._configure(False)
        with patch("langsmith.get_current_run_tree", side_effect=AssertionError("不应调用")):
            tracing.annotate_intent("book", False)


if __name__ == "__main__":
    unittest.main()