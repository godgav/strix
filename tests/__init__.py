"""Use the locked LiteLLM catalog before test collection imports any providers."""

import os


os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "true"
