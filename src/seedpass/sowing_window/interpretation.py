from dataclasses import dataclass
from ..domain import FollowUp, InputError, continuation, integer, wording
from .contracts import Expansion, Window, cleaned_words, configured


@dataclass(frozen=True)
class IntakeWindow:
    window: Window
    flexibility: int
    explicit: bool

    @classmethod
    def requested(cls, propagation_plan, at, settings):
        span = integer(settings.get('default_seconds', 3600), 'default duration', 60, 86400)
        raw = propagation_plan.get('window')
        explicit = raw is not None
        pick = Window.parse(raw if explicit else [at, at+span], 'requested window')
        minimum = integer(settings.get('min_seconds', 60), 'minimum duration', 1, 86400)
        maximum = integer(settings.get('max_seconds', 86400), 'maximum duration', minimum, 86400*7)
        if pick.stop - pick.start > maximum or pick.stop - pick.start < minimum:
            raise InputError('requested window has unusable duration')
        flexibility = integer(propagation_plan.get('flex_seconds', 0), 'flex_seconds', 0, maximum)
        return cls(pick, flexibility, explicit)

    def available(self):
        return max(0, self.window.start-self.flexibility), self.window.stop+self.flexibility


def known_crops(frame):
    """Crop names the released catalogue states, plus any configured vocabulary."""
    names = []
    config = frame.data.get('config', {})
    listed = config.get('crops', []) if isinstance(config, dict) else []
    for item in listed if isinstance(listed, list) else []:
        if isinstance(item, str) and item.strip():
            names.append(item.strip())
    for raw in frame.data.get('records', []):
        if not isinstance(raw, dict):
            continue
        meta = raw.get('meta', {})
        if isinstance(meta, dict):
            stated = meta.get('crop')
            if isinstance(stated, str) and stated.strip():
                names.append(stated.strip())
            elif isinstance(stated, list):
                names.extend(name.strip() for name in stated if isinstance(name, str) and name.strip())
        for tag in raw.get('tags', []) if isinstance(raw.get('tags'), list) else []:
            if isinstance(tag, str) and tag.casefold().startswith('crop:'):
                names.append(tag.split(':', 1)[1].strip())
    return tuple(dict.fromkeys(name for name in names if name))


def interpret(query, frame, hint):
    config = configured(frame, 'window')
    request = IntakeWindow.requested(query.propagation_plan, query.at, config)
    venue = wording(query.propagation_plan.get('zone', ''), 'zone', 64)
    propagation_plan = query.propagation_plan | {'window': list(request.available()), 'zone': venue}
    propagation_plan['preferred_window'] = [request.window.start, request.window.stop]
    plan = continuation(query, known_crops(frame), FollowUp.decode(hint))
    if plan.purpose:
        propagation_plan['purpose'] = plan.purpose
    propagation_plan['crop'] = plan.crop
    propagation_plan['_plan'] = {'crop': plan.crop, 'purpose': plan.purpose,
                                 'carried': plan.carried, 'strict': plan.strict}
    seeds = list(query.seed_keywords)
    if plan.crop and plan.crop.casefold() not in query.text.casefold():
        seeds.append(plan.crop)
    # A continuing plan keeps the earlier search terms so a sparse refinement like
    # "early-maturing" still reaches the accessions the plan was about.
    if plan.carried:
        seeds.extend(plan.keywords)
    seeds = tuple(dict.fromkeys(seeds))
    cleaned = cleaned_words(propagation_plan.get('tags', []), 'intake tags')
    expansion = Expansion(seeds, () if request.explicit else ('default-window',))
    return expansion.extend(*cleaned), propagation_plan


def compare_windows(values, opening):
    selected = Window.parse(values, 'selected')
    other = Window.parse(opening, 'opening')
    minutes = selected.overlap(other) // 60
    return {'overlap_minutes': minutes, 'fits': selected.intersects(other),
            'starts_before_opening': selected.start < other.start}


def merge_openings(windows):
    merged = []
    for current in sorted(windows, key=lambda span:(span.start,span.stop)):
        if merged and current.start <= merged[-1].stop:
            previous = merged.pop()
            merged.append(Window(previous.start, max(previous.stop, current.stop)))
        else:
            merged.append(current)
    return merged


def free_segments(wanted, occupied):
    edge = wanted.start
    gaps = []
    for slot in merge_openings(occupied):
        if not wanted.intersects(slot):
            continue
        if edge < slot.start:
            gaps.append((edge,slot.start))
        edge = max(edge,slot.stop)
    if edge < wanted.stop:
        gaps.append((edge,wanted.stop))
    return gaps


def diagnostics(query, frame):
    config = configured(frame, 'window')
    active = IntakeWindow.requested(query.propagation_plan, query.at, config)
    occupied = []
    rejects = 0
    for raw in config.get('blocked', []):
        try:
            occupied.append(Window.parse(raw, 'blocked window'))
        except InputError:
            rejects += 1
    available = free_segments(active.window, occupied)
    return {'requested':active.available(), 'unavailable_intervals':len(occupied),
            'free_segments':available,'unreadable_intervals':rejects}
