from dataclasses import dataclass, field
from hashlib import sha256
from math import isfinite
import json
import re
from unicodedata import category, normalize


class InputError(ValueError):
    """A submitted record or query violates its contract."""


class RevisionConflict(InputError):
    """The writer's view of the active version is stale."""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def fingerprint(value):
    return sha256(canonical(value).encode()).hexdigest()


def object_value(value, label):
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise InputError(f'{label}: expected object')
    return value


def rows(value, label, ceiling=1000):
    if not isinstance(value, list) or len(value) > ceiling:
        raise InputError(f'{label}: invalid list length')
    return value


def wording(value, label, ceiling=4000):
    if not isinstance(value, str) or len(value) > ceiling:
        raise InputError(f'{label}: invalid text')
    return value.strip()


def integer(value, label, minimum=0, maximum=2**52):
    if type(value) is not int or not minimum <= value <= maximum:
        raise InputError(f'{label}: expected integer in [{minimum}, {maximum}]')
    return value


def number(value, label, minimum=-1e9, maximum=1e9):
    if type(value) not in (int, float) or not minimum <= value <= maximum or not isfinite(value):
        raise InputError(f'{label}: number outside allowed range')
    return float(value)


def string_set(items, label):
    return frozenset(wording(item, label, 100) for item in rows(items, label, 64)) - {''}


@dataclass(frozen=True)
class Span:
    text: str
    start: int
    end: int


def tokens(original):
    # Cluster combining marks before normalizing so expanded/composed text retains
    # the source interval, including when a ligature expands to multiple letters.
    folded = []
    origin = []
    offset = 0
    while offset < len(original):
        end = offset + 1
        while end < len(original) and category(original[end]).startswith('M'):
            end += 1
        chars = normalize('NFKC', original[offset:end]).casefold()
        folded.append(chars)
        origin.extend([(offset, end)] * len(chars))
        offset = end
    return tuple(Span(match.group(), origin[match.start()][0], origin[match.end()-1][1])
                 for match in re.finditer(r'[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+', ''.join(folded)))


def terms(text):
    return tuple(span.text for span in tokens(text))


@dataclass(frozen=True)
class GrowerIdentity:
    key: str
    roles: frozenset[str] = frozenset()
    operator: bool = False


@dataclass(frozen=True)
class NurseryRevision:
    cursor: int
    generation: int
    digest: str


@dataclass(frozen=True)
class DispatchView:
    manifest_revision: NurseryRevision
    data: dict


@dataclass(frozen=True)
class SowingBrief:
    actor: GrowerIdentity
    text: str
    seed_keywords: tuple[str, ...]
    at: int
    limit: int
    propagation_plan: dict
    intake_notes: tuple[str, ...] = ()
    session: str = ''
    turn: int = 0


def make_query(raw, actor, now, seed_keywords=None, intake_notes=(), context_transform=dict):
    object_value(raw, 'query')
    text = wording(raw.get('text', ''), 'text', 600)
    at = integer(raw.get('at', now), 'at')
    limit = integer(raw.get('limit', 3), 'limit', 1, 20)
    session = wording(raw.get('session', ''), 'session', 80)
    turn = integer(raw.get('turn', 0), 'turn', 0, 100000)
    if bool(session) != bool(turn):
        raise InputError('session and positive turn must appear together')
    propagation_plan = context_transform(object_value(raw.get('context', {}), 'context'))
    return SowingBrief(actor, text, terms(text) if seed_keywords is None else tuple(seed_keywords), at, limit, propagation_plan,
                 tuple(intake_notes), session, turn)


@dataclass(frozen=True)
class AccessionPassport:
    key: str
    label: str
    group: str
    begin: int
    until: int
    updated: int
    text: str
    tags: tuple[str, ...]
    roles: frozenset[str]
    propagation_data: dict

    @classmethod
    def parse(cls, raw):
        object_value(raw, 'record')
        key = wording(raw.get('id', ''), 'id', 80)
        label = wording(raw.get('label', ''), 'label', 200)
        if not key or not label:
            raise InputError('record id and label required')
        begin = integer(raw.get('begin', 0), 'begin')
        until = integer(raw.get('until', 2**52), 'until')
        if begin >= until:
            raise InputError('invalid effective interval')
        return cls(key, label, wording(raw.get('group', 'general'), 'group', 80), begin, until,
                   integer(raw.get('updated', begin), 'updated'), wording(raw.get('text', ''), 'body'),
                   tuple(sorted(string_set(raw.get('tags', []), 'tags'))), string_set(raw.get('roles', []), 'roles'),
                   object_value(raw.get('meta', {}), 'meta'))


@dataclass(frozen=True)
class CropAccessions:
    manifest_revision: NurseryRevision
    records: tuple[AccessionPassport, ...]
    seed_facts: dict = field(default_factory=dict)
    quarantine_log: tuple[str, ...] = ()


@dataclass(frozen=True)
class LotProspect:
    record: AccessionPassport
    score: float
    accession_routes: tuple[str, ...]
    passport_basis: dict = field(default_factory=dict)


def live(record, at):
    return record.begin <= at < record.until and record.updated <= at


def fresh(records, at):
    return tuple(record for record in records if live(record, at))


def read_records(raw):
    found = {}
    rejected = []
    for index, row in enumerate(rows(raw, 'records')):
        try:
            rec = AccessionPassport.parse(row)
            if rec.key in found:
                raise InputError('duplicate record key')
            found[rec.key] = rec
        except InputError as reason:
            rejected.append(f'row {index + 1}: {reason}')
    return tuple(found.values()), tuple(rejected)


def is_visible(record, actor):
    return not record.roles or bool(record.roles & actor.roles)


def _word_present(needle, haystack):
    if needle.isascii():
        pattern = r'(?<![a-z0-9])' + re.escape(needle) + r's?(?![a-z0-9])'
        return re.search(pattern, haystack) is not None
    return needle in haystack


REPLACEMENT = re.compile(r'换|另找|另外|别的|其他|其它|\b(?:another|other|different|switch|swap|instead)\b', re.IGNORECASE)

SWITCH = re.compile(
    r'\b(?:switch|change|move|go|look|search|find|check)(?:\s+\w+){0,2}?\s+to\s+([A-Za-z][A-Za-z-]{1,30})\b',
    re.IGNORECASE)

SWITCH_STOPWORDS = frozenset({
    'a', 'an', 'the', 'one', 'ones', 'some', 'another', 'other', 'others', 'different',
    'stronger', 'better', 'earlier', 'later', 'first', 'next', 'same',
    'early', 'late', 'lodging', 'resistant', 'dwarf', 'drought', 'salt', 'cold', 'heat',
    'high', 'low', 'quick', 'fast', 'strong', 'hard', 'soft', 'new', 'old', 'best', 'local',
    'spring', 'winter', 'autumn', 'summer', 'grain', 'pulse', 'kind', 'type', 'variety',
})


def switched_crop(text):
    """The English crop named after an explicit switch, even if unstocked.

    "switch to wheat" must move the plan to wheat so a stale bonus cannot keep
    offering the old crop; a stopword or trait target ("switch to a stronger one")
    leaves the plan alone. Chinese switches resolve through the known-crop
    vocabulary instead, so trait phrases like 早熟 are never read as crops.
    """
    match = SWITCH.search(text)
    if not match:
        return ''
    target = match.group(1).strip()
    if target.casefold() in SWITCH_STOPWORDS:
        return ''
    return target


def crop_evidence(record):
    """Crop names an accession itself states, without guessing from prose."""
    stated = record.propagation_data.get('crop')
    values = [record.label, ' '.join(record.tags)]
    if isinstance(stated, str):
        values.append(stated)
    elif isinstance(stated, list):
        values.extend(item for item in stated if isinstance(item, str))
    return ' '.join(values).casefold()


def matches_crop(record, crop):
    wanted = crop.strip().casefold()
    if not wanted:
        return True
    return _word_present(wanted, crop_evidence(record))


@dataclass(frozen=True)
class FollowUp:
    """The parts of a prior turn that a later turn may reuse."""

    crop: str = ''
    purpose: str = ''
    keywords: tuple[str, ...] = ()
    carried: bool = False
    strict: bool = True

    @classmethod
    def decode(cls, anchor):
        if not anchor:
            return cls()
        try:
            raw = json.loads(anchor)
        except (TypeError, ValueError):
            return cls()
        if not isinstance(raw, dict):
            return cls()
        def clean(value):
            return value.strip() if isinstance(value, str) else ''
        keywords = raw.get('keywords')
        selected = keywords if isinstance(keywords, list) else []
        return cls(clean(raw.get('crop')), clean(raw.get('purpose')),
                   tuple(item for item in selected if isinstance(item, str) and item))

    def encode(self):
        if not (self.crop or self.purpose or self.keywords):
            return ''
        return canonical({'crop': self.crop, 'purpose': self.purpose,
                          'keywords': list(self.keywords)})


def crop_from_query(text, crops):
    """Resolve an explicit crop when this turn names one of the known crops."""
    folded = text.casefold()
    named = [crop for crop in crops if crop and _word_present(crop.casefold(), folded)]
    return max(named, key=len) if named else ''


def continuation(query, crops, prior):
    """Decide how much of a prior selection plan this turn keeps in force.

    A named crop starts a plan for it: a different crop drops the prior crop's
    ordering bonus and search terms, while the same crop keeps them. A turn that
    names no crop continues the prior plan. A replacement phrase ("another,
    lodging-resistant one") keeps the crop as a ranking preference only, so other
    crops with stronger passport evidence can still be offered. Purpose carries
    unless restated.
    """
    stated_crop = query.propagation_plan.get('crop')
    stated_crop = stated_crop.strip() if isinstance(stated_crop, str) else ''
    crop = stated_crop or crop_from_query(query.text, crops) or switched_crop(query.text)
    raw = query.propagation_plan.get('purpose')
    stated_purpose = raw.strip() if isinstance(raw, str) else ''
    purpose = stated_purpose or prior.purpose
    if crop:
        carried = bool(prior.crop) and crop.casefold() == prior.crop.casefold()
        return FollowUp(crop, purpose, prior.keywords if carried else (), carried, True)
    if prior.crop or prior.keywords:
        soft = replacement_requested(query.text)
        return FollowUp(prior.crop, purpose, prior.keywords, True, not soft)
    return FollowUp('', purpose, (), False, True)


def replacement_requested(text):
    return bool(REPLACEMENT.search(text))


def bounded_range(value, label, ceiling_min, ceiling_max):
    bounds = rows(value, label, 2)
    if len(bounds) != 2:
        raise InputError(f'{label}: provide both bounds')
    low = number(bounds[0], label, ceiling_min, ceiling_max)
    high = number(bounds[1], label, ceiling_min, ceiling_max)
    if high < low:
        raise InputError(f'{label}: upper bound must not precede lower bound')
    return [low, high]


def working_window(raw, label, smallest, longest):
    window = rows(raw, label, 2)
    if len(window) != 2:
        raise InputError(f'{label}: availability requires two timestamps')
    starts = integer(window[0], label)
    finishes = integer(window[1], label)
    if not smallest <= finishes - starts <= longest:
        raise InputError(f'{label}: invalid operating duration')
    return [starts, finishes]


def classified_labels(values, label, maximum):
    found = string_set(rows(values,label,maximum), label)
    return sorted(found)
