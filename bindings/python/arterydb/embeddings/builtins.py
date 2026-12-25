"""Built-in lazy-imported embedding function adapters."""

import os
from functools import cached_property
from typing import Any

from .base import TextEmbeddingFunction
from .registry import register


def _lazy_import(package: str) -> Any:
    try:
        return __import__(package)
    except ImportError as err:
        raise ImportError(
            f"Optional dependency '{package}' is required for this embedding function. "
            f"Install it with `pip install {package}`."
        ) from err


@register("openai")
class OpenAIEmbeddings(TextEmbeddingFunction):
    """OpenAI text embeddings adapter (imports `openai` lazily)."""

    name: str = "text-embedding-ada-002"
    dim: int | None = None
    base_url: str | None = None
    default_headers: dict[str, str] | None = None
    organization: str | None = None
    api_key: str | None = None
    use_azure: bool = False

    @staticmethod
    def sensitive_keys() -> list[str]:
        return ["api_key"]

    def ndims(self) -> int:
        if self.dim is not None:
            return self.dim
        defaults = {
            "text-embedding-ada-002": 1536,
            "text-embedding-3-small": 1536,
            "text-embedding-3-large": 3072,
        }
        if self.name in defaults:
            return defaults[self.name]
        raise ValueError(f"Unknown OpenAI embedding model dimension for {self.name!r}; pass dim=...")

    @cached_property
    def _client(self) -> Any:
        openai = _lazy_import("openai")
        key = self.api_key or os.environ.get("OPENAI_API_KEY")
        kwargs: dict[str, Any] = {}
        if key is not None:
            kwargs["api_key"] = key
        if self.base_url is not None:
            kwargs["base_url"] = self.base_url
        if self.default_headers is not None:
            kwargs["default_headers"] = self.default_headers
        if self.organization is not None:
            kwargs["organization"] = self.organization
        client_cls = openai.AzureOpenAI if self.use_azure else openai.OpenAI
        return client_cls(**kwargs)

    def generate_embeddings(self, texts: Any, *args: Any, **kwargs: Any) -> list[Any]:
        params: dict[str, Any] = {"input": texts, "model": self.name}
        if self.dim is not None and not self.name.startswith("text-embedding-ada"):
            params["dimensions"] = self.dim
        response = self._client.embeddings.create(**params)
        return [item.embedding for item in response.data]


@register("sentence-transformers")
class SentenceTransformerEmbeddings(TextEmbeddingFunction):
    """Sentence-Transformers adapter (imports `sentence_transformers` lazily)."""

    name: str = "all-MiniLM-L6-v2"
    device: str = "cpu"
    normalize: bool = True
    trust_remote_code: bool = False
    revision: str | None = None

    @cached_property
    def _model(self) -> Any:
        st = _lazy_import("sentence_transformers")
        kwargs: dict[str, Any] = {"device": self.device, "trust_remote_code": self.trust_remote_code}
        if self.revision is not None:
            kwargs["revision"] = self.revision
        return st.SentenceTransformer(self.name, **kwargs)

    def ndims(self) -> int:
        return int(self._model.get_sentence_embedding_dimension())

    def generate_embeddings(self, texts: Any, *args: Any, **kwargs: Any) -> list[Any]:
        vectors = self._model.encode(texts, normalize_embeddings=self.normalize)
        return vectors.tolist() if hasattr(vectors, "tolist") else [list(v) for v in vectors]


@register("ollama")
class OllamaEmbeddings(TextEmbeddingFunction):
    """Ollama embeddings adapter (imports `ollama` lazily)."""

    name: str = "nomic-embed-text"
    host: str = "http://localhost:11434"
    options: dict[str, Any] | None = None
    keep_alive: str | int | None = None
    ollama_client_kwargs: dict[str, Any] | None = None

    @cached_property
    def _client(self) -> Any:
        ollama = _lazy_import("ollama")
        kwargs = dict(self.ollama_client_kwargs or {})
        kwargs.setdefault("host", self.host)
        return ollama.Client(**kwargs)

    def ndims(self) -> int:
        if not hasattr(self, "_ndims"):
            self._ndims = len(self.generate_embeddings(["test"])[0])
        return self._ndims

    def generate_embeddings(self, texts: Any, *args: Any, **kwargs: Any) -> list[Any]:
        params: dict[str, Any] = {"model": self.name, "input": texts}
        if self.options is not None:
            params["options"] = self.options
        if self.keep_alive is not None:
            params["keep_alive"] = self.keep_alive
        response = self._client.embed(**params)
        embeddings = response["embeddings"] if isinstance(response, dict) else response.embeddings
        return [list(v) for v in embeddings]


@register("huggingface")
class TransformersEmbeddingFunction(TextEmbeddingFunction):
    """HuggingFace Transformers adapter (imports `transformers` and `torch` lazily)."""

    name: str = "BAAI/bge-small-en-v1.5"
    device: str = "cpu"
    trust_remote_code: bool = False
    revision: str | None = None

    @cached_property
    def _tokenizer_and_model(self) -> tuple[Any, Any]:
        transformers = _lazy_import("transformers")
        kwargs: dict[str, Any] = {"trust_remote_code": self.trust_remote_code}
        if self.revision is not None:
            kwargs["revision"] = self.revision
        tokenizer = transformers.AutoTokenizer.from_pretrained(self.name, **kwargs)
        model = transformers.AutoModel.from_pretrained(self.name, **kwargs).to(self.device)
        model.eval()
        return tokenizer, model

    def ndims(self) -> int:
        _, model = self._tokenizer_and_model
        return int(model.config.hidden_size)

    def generate_embeddings(self, texts: Any, *args: Any, **kwargs: Any) -> list[Any]:
        torch = _lazy_import("torch")
        tokenizer, model = self._tokenizer_and_model
        inputs = tokenizer(texts, padding=True, truncation=True, return_tensors="pt").to(self.device)
        with torch.no_grad():
            outputs = model(**inputs)
            pooled = outputs.last_hidden_state.mean(dim=1)
        return pooled.cpu().tolist()
