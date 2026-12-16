# AI-assisted tools generated or optimized code for a Perkan similar-cards text matcher; human developers reviewed, tested, and validated it for security and reproducibility.
"""Plain text matching of cards: TF-IDF (unigrams and bigrams, English stop words, sublinear tf, project name
counted twice) and cosine similarity. No AI, no external service, no dependency. Used by the similar_cards tool."""
import math
import re

STOP_WORDS = frozenset(
    'a about above after again against all am an and any are as at be because been before being below between both '
    'but by can did do does doing down during each few for from further had has have having he her here hers him his '
    'how i if in into is it its itself just me more most my no nor not now of off on once only or other our ours out '
    'over own same she should so some such than that the their theirs them then there these they this those through '
    'to too under until up very was we were what when where which while who whom why will with you your yours'.split())


def card_text(card):
    """The text a card is matched on: project (twice), title and description, with the 'Shipped:' lines, the
    'Decisions made' paragraph and ticked-box marks removed (they describe the outcome, not the work)."""
    desc = card.get('description') or ''
    desc = re.sub(r'(?m)^.*Shipped:.*$', '', desc)
    desc = re.sub(r'(?s)\*\*Decisions made.*?(?=\n\n|\Z)', '', desc).replace('[x]', '[ ]')
    project = card.get('project') or ''
    return ('%s %s %s %s' % (project, project, card.get('title') or '', desc))[:1500]


def terms(text):
    words = [w for w in re.findall(r'[a-z0-9]+', text.lower()) if w not in STOP_WORDS and len(w) > 1]
    return words + ['%s %s' % (a, b) for a, b in zip(words, words[1:])]


def _vectors(docs):
    """L2-normalised sublinear TF-IDF vectors (dicts) for the documents, idf from the documents themselves."""
    counts = []
    df = {}
    for d in docs:
        c = {}
        for t in terms(d):
            c[t] = c.get(t, 0) + 1
        counts.append(c)
        for t in c:
            df[t] = df.get(t, 0) + 1
    n = len(docs)
    out = []
    for c in counts:
        v = {t: (1 + math.log(f)) * (math.log((1 + n) / (1 + df[t])) + 1) for t, f in c.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        out.append({t: x / norm for t, x in v.items()})
    return out


def rank(target, candidates):
    """[(similarity, candidate)] best first for the candidate cards against the target card."""
    if not candidates:
        return []
    vecs = _vectors([card_text(target)] + [card_text(c) for c in candidates])
    t, rest = vecs[0], vecs[1:]
    scored = [(sum(w * v.get(k, 0.0) for k, w in t.items()), c) for v, c in zip(rest, candidates)]
    scored.sort(key=lambda p: -p[0])
    return scored
