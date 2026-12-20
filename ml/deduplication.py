"""Déduplication exacte (SHA-256 + `discussionIdentique`) et quasi-duplication MinHash LSH / Jaccard."""

from __future__ import annotations

import hashlib
import random
from collections import defaultdict
from typing import Sequence

from ml.an_ingestion import compute_text_sha256, normalize_for_hash
from ml.schema import AmendementRecord, DedupStats

_SHINGLE_N = 3
_NUM_BANDS = 16
_ROWS_PER_BAND = 4
_NUM_PERM = _NUM_BANDS * _ROWS_PER_BAND  # 64 permutations
_MERSENNE_P = (1 << 61) - 1

_rng = random.Random(0)
_HASH_PARAMS: tuple[tuple[int, int], ...] = tuple(
    (_rng.randrange(1, _MERSENNE_P), _rng.randrange(0, _MERSENNE_P))
    for _ in range(_NUM_PERM)
)


def _canonical_sort_key(rec: AmendementRecord) -> tuple[int, int, str, str]:
    """Sélection déterministe du représentant canonique d'un groupe de doublons.

    Priorité :
      1. Possède au moins un label officiel Art. 40 ou Art. 45.
      2. Possède un exposé sommaire renseigné.
      3. Date de dépôt la plus ancienne (si connue).
      4. `uid` minimal (ordre lexicographique).
    """
    has_label = 0 if (rec.label_art40 is not None or rec.label_art45 is not None) else 1
    has_expose = 0 if rec.expose_sommaire_clean else 1
    date_key = rec.date_depot if rec.date_depot else "9999-99-99"
    return (has_label, has_expose, date_key, rec.uid)


def _word_shingles(text: str, n: int = _SHINGLE_N) -> set[str]:
    norm = normalize_for_hash(text)
    if not norm:
        return set()
    tokens = norm.split()
    if len(tokens) < n:
        return {" ".join(tokens)}
    return {" ".join(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def _shingle_hash(shingle: str) -> int:
    digest = hashlib.blake2b(shingle.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") & _MERSENNE_P


def _minhash_signature(shingles: set[str]) -> list[int]:
    """Calcule une signature MinHash déterministe de longueur 64 sur un ensemble de n-grammes."""
    if not shingles:
        return [0] * _NUM_PERM
    hashes = [_shingle_hash(sh) for sh in shingles]
    sig: list[int] = []
    for a, b in _HASH_PARAMS:
        sig.append(min((a * h + b) % _MERSENNE_P for h in hashes))
    return sig


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / len(a | b)


def deduplicate_records(
    records: Sequence[AmendementRecord],
    similarity_threshold: float = 0.90,
    min_tokens_for_near_dedup: int = 12,
) -> tuple[list[AmendementRecord], DedupStats]:
    """Déduplique avant split : exact SHA-256, `discussionIdentique`, puis quasi-doublons.

    Garantit qu'un même texte ou groupe de discussion ne se retrouve pas dupliqué
    entre `train`, `val` et `test`.
    """
    stats = DedupStats(
        input_count=len(records),
        similarity_threshold=similarity_threshold,
    )

    # Tri déterministe pour garder systématiquement le meilleur représentant.
    ordered = sorted(records, key=_canonical_sort_key)

    # Étape 1 : déduplication exacte par SHA-256 normalisé et `discussionIdentique.idDiscussion`.
    seen_sha: set[str] = set()
    seen_disc: set[str] = set()
    after_exact: list[AmendementRecord] = []

    for rec in ordered:
        sha = rec.text_sha256 or compute_text_sha256(rec.dispositif_clean, rec.expose_sommaire_clean)
        rec.text_sha256 = sha

        if rec.id_discussion_identique and rec.id_discussion_identique in seen_disc:
            stats.removed_discussion_identique += 1
            continue

        if sha and sha in seen_sha:
            stats.removed_exact_sha256 += 1
            continue

        if rec.id_discussion_identique:
            seen_disc.add(rec.id_discussion_identique)
        if sha:
            seen_sha.add(sha)
        after_exact.append(rec)

    # Étape 2 : quasi-déduplication (MinHash LSH 16 bandes x 4 lignes + vérification Jaccard exacte).
    buckets: list[dict[tuple[int, ...], list[int]]] = [defaultdict(list) for _ in range(_NUM_BANDS)]
    kept: list[AmendementRecord] = []
    kept_shingles: list[set[str]] = []

    for rec in after_exact:
        full_text = f"{rec.dispositif_clean} {rec.expose_sommaire_clean}".strip()
        norm_tokens = normalize_for_hash(full_text).split()
        if len(norm_tokens) < min_tokens_for_near_dedup:
            kept.append(rec)
            kept_shingles.append(set())
            continue

        shingles = _word_shingles(full_text, n=_SHINGLE_N)
        sig = _minhash_signature(shingles)

        band_keys = [
            tuple(sig[b * _ROWS_PER_BAND : (b + 1) * _ROWS_PER_BAND])
            for b in range(_NUM_BANDS)
        ]

        candidates: set[int] = set()
        for b, key in enumerate(band_keys):
            candidates.update(buckets[b].get(key, ()))

        is_near_dup = False
        for idx in candidates:
            other_shingles = kept_shingles[idx]
            if not other_shingles:
                continue
            if _jaccard(shingles, other_shingles) >= similarity_threshold:
                is_near_dup = True
                break

        if is_near_dup:
            stats.removed_near_duplicate += 1
            continue

        new_idx = len(kept)
        kept.append(rec)
        kept_shingles.append(shingles)
        for b, key in enumerate(band_keys):
            buckets[b][key].append(new_idx)

    stats.output_count = len(kept)
    return kept, stats
