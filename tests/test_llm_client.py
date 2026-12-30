"""El cliente de Gemini debe hablar con v1beta, la unica API que acepta system_instruction.

Del 2026-11-07 al 2026-11-13 el radar estuvo en modo degradado: google-genai 3.x
cambio la API por defecto a v1, que responde 400 a system_instruction, y como el
SDK no tenia version fijada el CI lo actualizo solo. El workflow seguia en verde.
"""
import os
import unittest
from unittest import mock


class GeminiClientTests(unittest.TestCase):
    def test_client_uses_v1beta_regardless_of_sdk_default(self):
        from src.llm_rank import make_client

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}):
            client = make_client()

        self.assertEqual(client._api_client._http_options.api_version, "v1beta")

    def test_rank_batch_builds_its_client_through_make_client(self):
        """Si alguien vuelve a escribir genai.Client() a pelo, este test falla."""
        import inspect
        import src.llm_rank as llm_rank

        source = inspect.getsource(llm_rank.rank_batch)
        self.assertIn("make_client()", source)
        self.assertNotIn("genai.Client(", source)

    def test_model_comes_from_the_environment_with_a_safe_default(self):
        from src.llm_rank import DEFAULT_GEMINI_MODEL, gemini_model

        self.assertEqual(DEFAULT_GEMINI_MODEL, "gemini-2.5-flash")
        # Una variable de repositorio sin definir llega al workflow como cadena vacía.
        for value, expected in (("", DEFAULT_GEMINI_MODEL), ("  ", DEFAULT_GEMINI_MODEL), (" otro-modelo ", "otro-modelo")):
            with mock.patch.dict(os.environ, {"GEMINI_MODEL": value}):
                self.assertEqual(gemini_model(), expected)

    def test_the_configured_model_is_the_one_requested(self):
        import src.llm_rank as llm_rank

        fake = mock.Mock()
        fake.models.generate_content.return_value.text = '{"briefing": {}, "results": []}'
        with mock.patch.dict(os.environ, {"GEMINI_MODEL": "otro-modelo"}), mock.patch.object(llm_rank, "client", fake):
            llm_rank.rank_batch([])
        self.assertEqual(fake.models.generate_content.call_args.kwargs["model"], "otro-modelo")

    def test_daily_workflow_passes_the_variable(self):
        from pathlib import Path
        import yaml

        root = Path(__file__).resolve().parent.parent
        steps = yaml.safe_load((root / ".github/workflows/daily.yml").read_text(encoding="utf-8"))["jobs"]["generate"]["steps"]
        env = next(s for s in steps if s.get("id") == "generate")["env"]
        self.assertEqual(env["GEMINI_MODEL"], "${{ vars.GEMINI_MODEL }}")


if __name__ == "__main__":
    unittest.main()
