"""Пошук книжок за описом сюжету (FR-09).

Прототип: TF-IDF і косинусна схожість по назві, жанру й опису. Це той самий шлях, що в цільовій
системі є фолбеком, коли AI-модель недоступна (розділ 10.4), тому відповідь має `degraded: true`.
Семантичний пошук через ембединги й pgvector запланований.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

_WORD = re.compile(r"[a-zа-щьюяґєії'’ʼ]+", re.IGNORECASE)
_STOP = {
    "про", "який", "яка", "яке", "які", "що", "щоб", "це", "цей", "ця", "і", "й", "та", "але", "або", "на",
    "в", "у", "з", "із", "зі", "до", "від", "по", "за", "для", "як", "його", "її", "їх", "він", "вона", "вони",
    "щось", "хочу", "книжку", "книга", "книжка", "історія", "історію", "де", "коли", "дуже", "може", "так",
    "the", "and", "about", "with", "for",
}
_STEM = 5  # грубий стемінг: перші 5 літер слова добре зводять українські відмінки


def tokens(text: str) -> list[str]:
    words = (re.sub("['’ʼ]", "", w.lower()) for w in _WORD.findall(text))
    return [w[:_STEM] for w in words if len(w) > 2 and w not in _STOP]


@dataclass
class Hit:
    book_id: str
    similarity: float


class PlotIndex:
    def __init__(self, documents: dict[str, str]) -> None:
        self._tf: dict[str, Counter[str]] = {k: Counter(tokens(v)) for k, v in documents.items()}
        df: Counter[str] = Counter()
        for tf in self._tf.values():
            df.update(tf.keys())
        n = len(self._tf) or 1
        self._idf = {t: math.log((1 + n) / (1 + c)) + 1.0 for t, c in df.items()}
        self._vectors = {k: self._weigh(tf) for k, tf in self._tf.items()}

    def _weigh(self, tf: Counter[str]) -> dict[str, float]:
        vec = {t: (1 + math.log(c)) * self._idf.get(t, 0.0) for t, c in tf.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {t: v / norm for t, v in vec.items()}

    def search(self, query: str, limit: int = 10) -> list[Hit]:
        q = self._weigh(Counter(tokens(query)))
        hits = []
        for book_id, vec in self._vectors.items():
            score = sum(w * vec.get(t, 0.0) for t, w in q.items())
            if score > 0:
                hits.append(Hit(book_id, round(min(score, 1.0), 3)))
        hits.sort(key=lambda h: (-h.similarity, h.book_id))
        return hits[:limit]
