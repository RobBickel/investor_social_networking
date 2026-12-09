import numpy as np
from fastembed import TextEmbedding
from . import config

_m = None


def model():
    global _m
    if _m is None:
        _m = TextEmbedding(config.EMBED_MODEL)
    return _m


def docs(texts):
    return [v.astype(np.float32).tolist() for v in model().embed(list(texts), batch_size=64)]


def query(text):
    return next(iter(model().query_embed([text]))).astype(np.float32).tolist()
