import json

from services import embedding_index as ei_mod
from services.embedding_index import EmbeddingIndex
from services.indexer import CodeIndex


def _minified_json(keys=200, value_chars=300):
    return json.dumps({f"key_{i}": "v" * value_chars for i in range(keys)})


def test_minified_json_chunks_hold_the_file_once(tmp_path):
    content = _minified_json()
    chunks = CodeIndex(str(tmp_path))._chunk_file(content, ".json", "data.json")

    total = sum(len(c["content"]) for c in chunks)
    assert total == len(content)
    assert max(len(c["content"]) for c in chunks) <= 4000
    assert "".join(c["content"] for c in chunks) == content


def test_char_window_line_numbers_follow_newlines(tmp_path):
    line = "x" * 3000
    content = "\n".join([line, line, line])
    chunks = CodeIndex(str(tmp_path))._chunk_by_chars(content, "f.txt")

    assert chunks[0]["line_start"] == 0
    assert chunks[-1]["line_end"] == 2


def test_pretty_json_keeps_per_key_chunks(tmp_path):
    content = json.dumps({"alpha": [1, 2, 3], "beta": {"x": 1}}, indent=2)
    chunks = CodeIndex(str(tmp_path))._chunk_file(content, ".json", "cfg.json")

    names = {c["name"] for c in chunks}
    assert {"alpha", "beta"} <= names


def test_python_class_and_methods_survive_the_bound(tmp_path):
    body = "\n".join(f"    def m{i}(self):\n        return {i}" for i in range(50))
    content = f"class Big:\n{body}\n"
    chunks = CodeIndex(str(tmp_path))._chunk_file(content, ".py", "big.py")

    names = {c["name"] for c in chunks}
    assert "Big" in names and "Big.m0" in names


class _Collection:
    def __init__(self):
        self.upserts = []

    def get(self, where=None, include=None, **kwargs):
        return {"ids": []}

    def delete(self, ids=None, where=None, **kwargs):
        pass

    def count(self):
        return sum(len(u["ids"]) for u in self.upserts)

    def upsert(self, **kwargs):
        self.upserts.append(kwargs)


class _Ollama:
    def embed_batch(self, texts, model=None):
        return [[0.1, 0.2, 0.3] for _ in texts]


class _FakeCodeIndex:
    def __init__(self, chunks, documents):
        self.chunks = chunks
        self.documents = documents

    def _load_index(self):
        pass


def _ready_index(tmp_path, collection):
    idx = EmbeddingIndex(str(tmp_path), ollama_client=_Ollama())
    idx._initialized = True
    idx._available = True
    idx._ollama_up = True
    idx._model_ok = True
    idx._ollama_ok = True
    idx._collection = collection
    return idx


def test_build_caps_stored_document_text(tmp_path):
    col = _Collection()
    chunks = {"a.py::f": {"doc_id": "a.py", "content": "y" * 50_000,
                          "name": "f", "type": "function"}}
    _ready_index(tmp_path, col).build(_FakeCodeIndex(chunks, {"a.py": {"tokens": 12_000}}))

    doc = col.upserts[0]["documents"][0]
    assert len(doc) < ei_mod._EMBED_MAX_CHARS + 200


def test_build_skips_files_too_large_to_embed(tmp_path):
    col = _Collection()
    chunks = {"big.json::chars_0": {"doc_id": "big.json", "content": "z" * 100,
                                    "name": None, "type": "block"}}
    idx = _ready_index(tmp_path, col)
    result = idx.build(_FakeCodeIndex(
        chunks, {"big.json": {"tokens": ei_mod._EMBED_MAX_FILE_TOKENS + 1}}))

    assert col.upserts == []
    assert result["files_skipped"] == 1
    assert "big.json" in idx._file_hashes
