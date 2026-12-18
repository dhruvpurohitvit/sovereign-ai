import os
import requests
from typing import Dict, List, Any
from langchain_openai import ChatOpenAI
from langchain_ollama import ChatOllama
from backend.logger import get_logger

log = get_logger("model_manager")

class ModelManager:
    def __init__(self):
        # Prefer vLLM OpenAI API endpoint (port 8001 or custom, NOT our own port 8000)
        self.vllm_base_url = os.getenv("VLLM_BASE_URL", "http://localhost:8001/v1")
        self.use_vllm = False
        from backend.model_config import OLLAMA_URL

        self.ollama_base_url = OLLAMA_URL

    def is_vllm_alive(self) -> bool:
        if not os.getenv("VLLM_BASE_URL"):
            return False
        try:
            resp = requests.get(f"{self.vllm_base_url}/models", timeout=1)
            return resp.status_code == 200
        except Exception:
            return False

    def list_available_models(self) -> List[Dict[str, Any]]:
        models = []
        # Check vLLM
        if self.is_vllm_alive():
            try:
                resp = requests.get(f"{self.vllm_base_url}/models", timeout=2)
                data = resp.json()
                for m in data.get("data", []):
                    models.append({
                        "id": m["id"],
                        "name": m["id"],
                        "provider": "vLLM",
                        "size": "unknown"
                    })
            except Exception as e:
                log.error(f"Failed to list vLLM models: {e}")
        
        # Check Ollama as fallback
        try:
            resp = requests.get(f"{self.ollama_base_url}/api/tags", timeout=2)
            if resp.status_code == 200:
                data = resp.json()
                for m in data.get("models", []):
                    models.append({
                        "id": m["name"],
                        "name": m["name"],
                        "provider": "Ollama",
                        "size": f"{m.get('size', 0) / (1024**3):.2f} GB"
                    })
        except Exception as e:
            log.error(f"Failed to list Ollama models: {e}")

        # Also include any downloaded GGUF / weights from models/downloads
        try:
            dl_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "models", "downloads"))
            if os.path.exists(dl_dir):
                for fname in os.listdir(dl_dir):
                    if (fname.endswith(".gguf") or fname.endswith(".safetensors")) and not fname.startswith("."):
                        fpath = os.path.join(dl_dir, fname)
                        size_mb = os.path.getsize(fpath) / (1024 * 1024)
                        size_str = f"{size_mb:.1f} MB" if size_mb < 1024 else f"{size_mb / 1024:.2f} GB"
                        models.append({
                            "id": fname,
                            "name": fname,
                            "provider": "Local Disk (models/downloads)",
                            "size": size_str
                        })
        except Exception as e:
            log.error(f"Failed to list downloaded models: {e}")

        return models

    # ------------------------------------------------------------ fast local chat

    _capabilities: Dict[str, List[str]] = {}

    def capabilities(self, model_id: str) -> List[str]:
        """What Ollama says the model can do (e.g. 'thinking', 'vision'); cached."""
        if model_id not in self._capabilities:
            try:
                resp = requests.post(f"{self.ollama_base_url}/api/show", json={"model": model_id}, timeout=3)
                self._capabilities[model_id] = resp.json().get("capabilities", []) if resp.ok else []
            except Exception:
                return []
        return self._capabilities[model_id]

    def get_llm(self, model_id: str, temperature: float = 0.0, num_ctx: int = 8192, think: bool = False):
        """
        A chat model client tuned for speed on one consumer GPU.

        - Qwen3 writes a long hidden reasoning pass before every answer unless told
          not to. That is off by default (answers start in well under a second)
          and on when the user asks for "Think deeply".
        - The model stays loaded in GPU memory between messages (keep_alive), so
          nobody waits for it to load again.
        """
        if self.is_vllm_alive():
            return ChatOpenAI(
                model=model_id,
                temperature=temperature,
                max_tokens=min(num_ctx, 4096),
                api_key="empty",
                base_url=self.vllm_base_url,
            )

        from backend.model_config import keep_alive

        options = {}
        is_qwen3 = model_id.lower().startswith("qwen3")
        if is_qwen3 and temperature == 0.0:
            # Qwen's own recommended sampling: greedy decoding makes Qwen3 repeat itself.
            options = {"temperature": 0.6, "top_p": 0.95, "top_k": 20} if think else \
                      {"temperature": 0.7, "top_p": 0.8, "top_k": 20}
        reasoning = None
        if "thinking" in self.capabilities(model_id):
            reasoning = bool(think)
        log.info(f"LLM {model_id} (ctx={num_ctx}, think={reasoning})")
        return ChatOllama(
            model=model_id,
            base_url=self.ollama_base_url,
            temperature=options.get("temperature", temperature),
            top_p=options.get("top_p"),
            top_k=options.get("top_k"),
            num_ctx=num_ctx,
            num_predict=8192 if think else 4096,  # stop a runaway answer from hogging the GPU
            keep_alive=keep_alive(),
            reasoning=reasoning,
        )

    def warm_up(self, model_id: str) -> bool:
        """Load a model into GPU memory now, so the first question is answered at full speed."""
        from backend.model_config import keep_alive

        try:
            resp = requests.post(
                f"{self.ollama_base_url}/api/generate",
                json={"model": model_id, "prompt": "", "keep_alive": keep_alive()},
                timeout=180,
            )
            return resp.ok
        except Exception as error:
            log.info(f"Warm-up of {model_id} skipped: {error}")
            return False


model_manager = ModelManager()
