"""Local lexical ranking over the same version-checked chunks as dense search."""
import math
import re
import unicodedata
from collections import Counter

HAN = r"[\u3400-\u9fff]+"
WORD = r"[a-z0-9]+(?:[./_-][a-z0-9]+)*"
ARTICLE = r"第\s*[0-9一二三四五六七八九十百千万零〇两]+\s*[条款章](?:之[一二三四五六七八九十百零〇0-9]+)?"
DOSE = r"(?<![a-z0-9.])\d+(?:\.\d+)?\s*(?:mg|μg|mcg|kg|ml|g|毫克|微克|毫升)(?![a-z])"


def analyze(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    tokens = []
    for token in re.findall(f"{HAN}|{WORD}", text):
        if re.fullmatch(HAN, token) and len(token) > 1:
            tokens.extend(token[i:i+2] for i in range(len(token)-1))
        else:
            tokens.append(token)
    anchors = {re.sub(r"\s+", "", item) for item in re.findall(f"{ARTICLE}|{DOSE}", text)}
    anchors.update(t for t in tokens if re.search("[a-z]", t) and re.search("[0-9]", t))
    return Counter(tokens) + Counter(anchors), anchors


def fuse(dense, query):
    """Equal-weight reciprocal rank fusion. Lexical misses cast no vote."""
    terms, requested = analyze(query)
    documents = [analyze(row["text"]) for row in dense]
    lengths = [sum(counts.values()) for counts, _ in documents]
    mean = sum(lengths) / len(lengths) or 1
    frequency = Counter(term for counts, _ in documents for term in terms if term in counts)
    lexical = []
    for pos, (counts, _) in enumerate(documents):
        norm = 1.2 * (0.25 + 0.75 * lengths[pos] / mean)
        score = sum(math.log1p((len(dense)-frequency[t]+0.5)/(frequency[t]+0.5))
                    * counts[t]*2.2/(counts[t]+norm) for t in terms if t in counts)
        if score:
            lexical.append((pos, score))
    lexical.sort(key=lambda item: (-item[1], dense[item[0]]["path"], dense[item[0]]["start_line"]))
    ranks = {pos: rank for rank, (pos, _) in enumerate(lexical, 1)}
    results = []
    for pos, row in enumerate(dense):
        score = 1/(61+pos)
        if pos in ranks:
            score += 1/(60+ranks[pos])
        results.append((row, score, {"dense_rank": pos+1, "bm25_rank": ranks.get(pos),
                        "matched_identifiers": sorted(requested & documents[pos][1]),
                        "missing_identifiers": sorted(requested - documents[pos][1])}))
    return sorted(results, key=lambda result: (-result[1], len(result[2]['missing_identifiers'])))
