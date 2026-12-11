"""Render-only MusicXML pre-pass for intra-measure deferred cross-voice ties.

Official Verovio 6.3.0's MusicXmlInput::CloseTie() drops a <tie type="stop"/>
when parsed before its matching <tie type="start"/> in a later-serialized voice
of the same measure. This pre-pass reorders only the <backup>-delimited voice
segments inside measures that contain such backward intra-measure tie stops,
leaving untouched scores and untouched measures byte-for-byte identical.

Original source files are never modified; this runs only on the transient XML
string sent to the isolated verovio_worker subprocess.
"""
from dataclasses import dataclass, field
from fractions import Fraction
import heapq
import re
import xml.etree.ElementTree as ET


_STEP_SEMITONES = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}
_PART_RE = re.compile(r'<part\b[^>]*>.*?</part\s*>', re.S)
_MEASURE_RE = re.compile(r'<measure\b[^>]*(?:/>|>.*?</measure\s*>)', re.S)


@dataclass
class _Segment:
    start_tick: int
    end_tick: int = 0
    elements: list[ET.Element] = field(default_factory=list)
    voices: set[str] = field(default_factory=set)
    first_staff: str | None = None


def _non_negative_int(text: str | None) -> int | None:
    if text is None:
        return None
    try:
        value = int(text.strip())
    except ValueError:
        return None
    return value if value >= 0 else None


def _pitch_key(note: ET.Element):
    pitch = note.find('pitch')
    if pitch is not None:
        step = (pitch.findtext('step') or '').strip().upper()
        if step not in _STEP_SEMITONES:
            return None
        try:
            octave = int((pitch.findtext('octave') or '').strip())
            alter = Fraction((pitch.findtext('alter') or '0').strip())
        except (ValueError, ZeroDivisionError):
            return None
        return ('pitch', (octave + 1) * 12 + _STEP_SEMITONES[step] + alter)
    unpitched = note.find('unpitched')
    if unpitched is not None:
        return (
            'unpitched',
            (unpitched.findtext('display-step') or '').strip(),
            (unpitched.findtext('display-octave') or '').strip(),
        )
    return None


def _reorder_measure(measure: ET.Element, part_divisions: int) -> tuple[ET.Element | None, int]:
    children = list(measure)
    if not children:
        return None, part_divisions

    # Pin leading measure-level headers before the first note/backup/forward.
    lead_end = 0
    while lead_end < len(children) and children[lead_end].tag not in ('note', 'backup', 'forward'):
        lead_end += 1
    leading = children[:lead_end]

    # Pin trailing <barline> elements at the end of the measure.
    trail_start = len(children)
    while trail_start > lead_end and children[trail_start - 1].tag == 'barline':
        trail_start -= 1
    trailing = children[trail_start:]
    body = children[lead_end:trail_start]

    unsafe = False
    for elem in leading:
        if elem.tag == 'attributes' and elem.find('divisions') is not None:
            div = _non_negative_int(elem.findtext('divisions'))
            if div is None or div <= 0:
                unsafe = True
            else:
                part_divisions = div

    if not body:
        return None, part_divisions

    cursor = 0
    prev_onset = 0
    mid_measure_divisions = False
    segments: list[_Segment] = []
    current = _Segment(start_tick=0)
    starts: list[tuple[int, str, object, int]] = []
    stops: list[tuple[int, str, object, int]] = []

    for elem in body:
        tag = elem.tag
        if tag == 'attributes':
            if elem.find('divisions') is not None:
                div = _non_negative_int(elem.findtext('divisions'))
                if div is not None and div > 0:
                    part_divisions = div
                else:
                    unsafe = True
                mid_measure_divisions = True
            current.elements.append(elem)
        elif tag == 'backup':
            dur = _non_negative_int(elem.findtext('duration'))
            if dur is None:
                unsafe = True
                continue
            if current.elements:
                current.end_tick = cursor
                segments.append(current)
            cursor -= dur
            if cursor < 0:
                unsafe = True
            prev_onset = cursor
            current = _Segment(start_tick=cursor)
        elif tag == 'forward':
            dur = _non_negative_int(elem.findtext('duration'))
            if dur is None:
                unsafe = True
            else:
                cursor += dur
                prev_onset = cursor
            current.elements.append(elem)
        elif tag == 'note':
            current.elements.append(elem)
            voice = (elem.findtext('voice') or '1').strip() or '1'
            current.voices.add(voice)
            if current.first_staff is None:
                current.first_staff = (elem.findtext('staff') or '1').strip() or '1'
            if elem.find('grace') is not None:
                onset = cursor
                dur = 0
            else:
                dur = _non_negative_int(elem.findtext('duration', '0'))
                if dur is None:
                    unsafe = True
                    dur = 0
                if elem.find('chord') is not None:
                    onset = prev_onset
                else:
                    onset = cursor
                    prev_onset = onset
                    cursor += dur
            key = _pitch_key(elem)
            if key is not None:
                seg_idx = len(segments)
                for tie in elem.findall('tie'):
                    ttype = tie.get('type')
                    if ttype == 'stop':
                        stops.append((seg_idx, voice, key, onset))
                    elif ttype == 'start':
                        starts.append((seg_idx, voice, key, onset + dur))
        else:
            current.elements.append(elem)

    if current.elements:
        current.end_tick = cursor
        segments.append(current)

    if unsafe or mid_measure_divisions or len(segments) < 2 or not starts or not stops:
        return None, part_divisions

    # Pair same-segment, same-voice ties 1-to-1 first (already chronological).
    unmatched_stops: dict[tuple[int, str, object, int], int] = {}
    for entry in stops:
        unmatched_stops[entry] = unmatched_stops.get(entry, 0) + 1

    rem_starts: list[tuple[int, str, object, int]] = []
    for entry in starts:
        if unmatched_stops.get(entry, 0) > 0:
            unmatched_stops[entry] -= 1
        else:
            rem_starts.append(entry)

    rem_stops: list[tuple[int, str, object, int]] = []
    for entry, count in unmatched_stops.items():
        if count > 0:
            rem_stops.extend([entry] * count)

    starts_by_kt: dict[tuple[object, int], list[int]] = {}
    for seg_idx, _voice, key, tick in rem_starts:
        starts_by_kt.setdefault((key, tick), []).append(seg_idx)

    stops_by_kt: dict[tuple[object, int], list[int]] = {}
    for seg_idx, _voice, key, tick in rem_stops:
        stops_by_kt.setdefault((key, tick), []).append(seg_idx)

    tie_edges: set[tuple[int, int]] = set()
    for kt, s_indices in starts_by_kt.items():
        e_indices = stops_by_kt.get(kt)
        if not e_indices:
            continue
        for s_idx in s_indices:
            for e_idx in e_indices:
                if s_idx != e_idx:
                    tie_edges.add((s_idx, e_idx))

    if not any(u > v for u, v in tie_edges):
        return None, part_divisions

    # Preserve chronological order of fragments belonging to the same voice.
    edges = set(tie_edges)
    voice_segments: dict[str, list[int]] = {}
    for idx, seg in enumerate(segments):
        for voice in seg.voices:
            voice_segments.setdefault(voice, []).append(idx)
    for idxs in voice_segments.values():
        for a, b in zip(idxs, idxs[1:]):
            edges.add((a, b))

    # Stable Kahn topological sort preferring original segment order.
    # Verovio's SelectLayer initializes m_currentLayer on staff 1 for the first
    # note in a measure (ignoring <staff>2</staff>), so keep a staff-1 segment
    # first whenever the original measure started on staff 1.
    n = len(segments)
    orig_first_staff = segments[0].first_staff
    adj: list[list[int]] = [[] for _ in range(n)]
    indeg = [0] * n
    for u, v in edges:
        adj[u].append(v)
        indeg[v] += 1

    heap = [i for i in range(n) if indeg[i] == 0]
    heapq.heapify(heap)
    order: list[int] = []
    while heap:
        if not order and orig_first_staff == '1':
            staff1_candidates = [i for i in heap if segments[i].first_staff == '1']
            if staff1_candidates:
                u = min(staff1_candidates)
                heap.remove(u)
                heapq.heapify(heap)
            else:
                u = heapq.heappop(heap)
        else:
            u = heapq.heappop(heap)
        order.append(u)
        for v in adj[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                heapq.heappush(heap, v)

    # Fail closed on mutual tie cycles, no-op ordering, or staff-1 displacement.
    if len(order) != n or order == list(range(n)):
        return None, part_divisions
    if orig_first_staff == '1' and segments[order[0]].first_staff not in (None, '1'):
        return None, part_divisions

    new_measure = ET.Element(measure.tag, measure.attrib)
    new_measure.text = measure.text
    new_measure.tail = measure.tail
    for elem in leading:
        new_measure.append(elem)

    emit_cursor = 0
    for idx in order:
        seg = segments[idx]
        if emit_cursor > seg.start_tick:
            backup = ET.Element('backup')
            dur_el = ET.SubElement(backup, 'duration')
            dur_el.text = str(emit_cursor - seg.start_tick)
            new_measure.append(backup)
        elif emit_cursor < seg.start_tick:
            forward = ET.Element('forward')
            dur_el = ET.SubElement(forward, 'duration')
            dur_el.text = str(seg.start_tick - emit_cursor)
            new_measure.append(forward)
        for elem in seg.elements:
            new_measure.append(elem)
        emit_cursor = seg.end_tick

    for elem in trailing:
        new_measure.append(elem)

    return new_measure, part_divisions


def _splice_measures(
    xml: str,
    et_parts: list[ET.Element],
    replacements: dict[tuple[int, int], ET.Element],
) -> str | None:
    part_matches = list(_PART_RE.finditer(xml))
    if len(part_matches) != len(et_parts):
        return None

    splices: list[tuple[int, int, str]] = []
    by_part: dict[int, list[tuple[int, ET.Element]]] = {}
    for (p_idx, m_idx), new_measure in replacements.items():
        by_part.setdefault(p_idx, []).append((m_idx, new_measure))

    for p_idx, items in by_part.items():
        pm = part_matches[p_idx]
        part_text = pm.group(0)
        measure_matches = list(_MEASURE_RE.finditer(part_text))
        if len(measure_matches) != len(et_parts[p_idx].findall('measure')):
            return None
        for m_idx, new_measure in items:
            mm = measure_matches[m_idx]
            try:
                parsed = ET.fromstring(mm.group(0))
            except ET.ParseError:
                return None
            if parsed.tag != new_measure.tag or parsed.attrib != new_measure.attrib:
                return None
            abs_start = pm.start() + mm.start()
            abs_end = pm.start() + mm.end()
            # Drop tail so surrounding whitespace outside the measure stays untouched.
            serialized = ET.Element(new_measure.tag, new_measure.attrib)
            serialized.text = new_measure.text
            for child in new_measure:
                serialized.append(child)
            splices.append((abs_start, abs_end, ET.tostring(serialized, encoding='unicode')))

    out = xml
    for start, end, text in sorted(splices, key=lambda item: item[0], reverse=True):
        out = out[:start] + text + out[end:]
    return out


def reorder_deferred_ties(xml: str) -> str:
    """Reorder intra-measure voice segments only where a tie stop precedes its start."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return xml
    if root.tag != 'score-partwise':
        return xml

    et_parts = root.findall('part')
    replacements: dict[tuple[int, int], ET.Element] = {}
    for p_idx, part in enumerate(et_parts):
        part_divisions = 1
        measures = part.findall('measure')
        for m_idx, measure in enumerate(measures):
            reordered, part_divisions = _reorder_measure(measure, part_divisions)
            if reordered is not None:
                replacements[(p_idx, m_idx)] = reordered

    if not replacements:
        return xml

    spliced = _splice_measures(xml, et_parts, replacements)
    if spliced is not None:
        return spliced

    for (p_idx, m_idx), new_measure in replacements.items():
        part = et_parts[p_idx]
        measures = part.findall('measure')
        target = measures[m_idx]
        child_pos = list(part).index(target)
        part[child_pos] = new_measure
    return ET.tostring(root, encoding='unicode')
