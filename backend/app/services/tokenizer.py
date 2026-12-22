from functools import lru_cache

import jieba

from app.core.config import BACKEND


@lru_cache
def get_tokenizer(dict_version: str):
    if dict_version != "v1":
        raise ValueError(f"未知技术词典版本 {dict_version}")
    tokenizer = jieba.Tokenizer()
    tokenizer.load_userdict(str(BACKEND / "app/resources/jieba_tech_dict_v1.txt"))
    return tokenizer


def segment(content: str, dict_version: str):
    return [word for word in get_tokenizer(dict_version).cut(content) if word.strip()]
