"""Milvus 2.5 collections (planning/data-model.md#milvus-25). Schemas are created here only (architecture A4)."""

from __future__ import annotations

from functools import lru_cache

from pymilvus import DataType, Function, FunctionType, MilvusClient

from consensus.core.config import get_settings

DENSE_DIM = 1024


def chunks_name() -> str:
    return f"chunks{get_settings().milvus_collection_suffix}"


def points_name() -> str:
    return f"points{get_settings().milvus_collection_suffix}"


@lru_cache(maxsize=4)
def _client(uri: str, token: str) -> MilvusClient:
    return MilvusClient(uri=uri, token=token or None)


def get_client() -> MilvusClient:
    s = get_settings()
    return _client(s.milvus_uri, s.milvus_token)


def _chunks_schema(c: MilvusClient):  # type: ignore[no-untyped-def]
    s = c.create_schema(auto_id=False, enable_dynamic_field=False)
    s.add_field("chunk_id", DataType.VARCHAR, is_primary=True, max_length=64)
    s.add_field(
        "text", DataType.VARCHAR, max_length=16384, enable_analyzer=True, analyzer_params={"type": "chinese"}
    )
    s.add_field("dense", DataType.FLOAT_VECTOR, dim=DENSE_DIM)
    s.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
    s.add_field("bm25", DataType.SPARSE_FLOAT_VECTOR)
    s.add_field("report_id", DataType.VARCHAR, max_length=32)
    s.add_field("stock_code", DataType.VARCHAR, max_length=6)
    s.add_field("broker_id", DataType.INT64)
    s.add_field("report_date", DataType.INT64)
    s.add_field("page_start", DataType.INT64)
    s.add_field("page_end", DataType.INT64)
    s.add_field("block_type", DataType.VARCHAR, max_length=20)
    s.add_function(
        Function(
            name="text_bm25",
            function_type=FunctionType.BM25,
            input_field_names=["text"],
            output_field_names=["bm25"],
        )
    )
    ip = c.prepare_index_params()
    ip.add_index("dense", index_type="HNSW", metric_type="COSINE", params={"M": 16, "efConstruction": 200})
    ip.add_index("sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="IP")
    ip.add_index("bm25", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25")
    return s, ip


def _points_schema(c: MilvusClient):  # type: ignore[no-untyped-def]
    s = c.create_schema(auto_id=False, enable_dynamic_field=False)
    s.add_field("point_id", DataType.VARCHAR, is_primary=True, max_length=40)
    s.add_field("dense", DataType.FLOAT_VECTOR, dim=DENSE_DIM)
    s.add_field("report_id", DataType.VARCHAR, max_length=32)
    s.add_field("stock_code", DataType.VARCHAR, max_length=6)
    s.add_field("broker_id", DataType.INT64)
    s.add_field("report_date", DataType.INT64)
    s.add_field("kind", DataType.VARCHAR, max_length=10)
    s.add_field("verified", DataType.BOOL)
    ip = c.prepare_index_params()
    ip.add_index("dense", index_type="HNSW", metric_type="COSINE", params={"M": 16, "efConstruction": 200})
    return s, ip


def ensure_collections() -> None:
    c = get_client()
    for name, build in ((chunks_name(), _chunks_schema), (points_name(), _points_schema)):
        if not c.has_collection(name):
            schema, index = build(c)
            c.create_collection(name, schema=schema, index_params=index, consistency_level="Strong")
        c.load_collection(name)


def drop_collections() -> None:
    c = get_client()
    for name in (chunks_name(), points_name()):
        if c.has_collection(name):
            c.drop_collection(name)
