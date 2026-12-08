import pytest


@pytest.fixture(autouse=True)
def no_real_model(monkeypatch):
    """Tests never call OpenAI, even when a key is set in the shell: that would cost money
    and make results depend on the model. Tests that need a model use a mock client."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
