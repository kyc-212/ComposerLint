"""Targeted unit and official-Verovio renderer tests for xml_tie_order."""
import xml.etree.ElementTree as ET

import pytest

from composerlint.renderers.verovio import render
from composerlint.renderers.xml_tie_order import reorder_deferred_ties
from composerlint.viewer_source import ViewerFailure
from test_v02_renderer_ties import deferred_tie_measure, endpoints, score


def _note(
    *,
    ident,
    step,
    octave,
    duration,
    voice,
    ntype,
    alter=None,
    staff=None,
    ties=(),
    dot=False,
    stem=None,
    chord=False,
):
    parts = [f'<note id="{ident}">']
    if chord:
        parts.append('<chord/>')
    pitch = f'<step>{step}</step>'
    if alter is not None:
        pitch += f'<alter>{alter}</alter>'
    pitch += f'<octave>{octave}</octave>'
    parts.append(f'<pitch>{pitch}</pitch>')
    parts.append(f'<duration>{duration}</duration>')
    for t in ties:
        parts.append(f'<tie type="{t}"/>')
    parts.append(f'<voice>{voice}</voice>')
    parts.append(f'<type>{ntype}</type>')
    if dot:
        parts.append('<dot/>')
    if stem is not None:
        parts.append(f'<stem>{stem}</stem>')
    if staff is not None:
        parts.append(f'<staff>{staff}</staff>')
    if ties:
        tied = ''.join(f'<tied type="{t}"/>' for t in ties)
        parts.append(f'<notations>{tied}</notations>')
    parts.append('</note>')
    return ''.join(parts)


def _rest(duration, voice, ntype, staff=None, hidden=False):
    attr = ' print-object="no"' if hidden else ''
    st = f'<staff>{staff}</staff>' if staff is not None else ''
    return f'<note{attr}><rest/><duration>{duration}</duration><voice>{voice}</voice><type>{ntype}</type>{st}</note>'


def test_untouched_score_returns_exact_original_string():
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!-- preserve comment -->\n'
        '<score-partwise version="4.0">\n'
        '  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>\n'
        '  <part id="P1">\n'
        '    <measure number="1" id="m1">\n'
        '      <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>\n'
        f'      {_note(ident="n1", step="C", octave=4, duration=8, voice="1", ntype="half", ties=("start",))}\n'
        f'      {_note(ident="n2", step="C", octave=4, duration=8, voice="1", ntype="half", ties=("stop", "start"))}\n'
        '      <backup><duration>16</duration></backup>\n'
        f'      {_rest(8, "2", "half")}\n'
        f'      {_note(ident="n3", step="E", octave=4, duration=8, voice="2", ntype="half")}\n'
        '    </measure>\n'
        '    <measure number="2" id="m2">\n'
        f'      {_note(ident="n4", step="C", octave=4, duration=16, voice="1", ntype="whole", ties=("stop",))}\n'
        '    </measure>\n'
        '  </part>\n'
        '</score-partwise>\n'
    )
    out = reorder_deferred_ties(xml)
    assert out is xml
    assert out == xml


def test_untouched_measures_stay_byte_for_byte_identical_when_one_measure_reorders():
    m1 = (
        '<measure number="1" id="m1">\n'
        '      <!-- m1 untouched -->\n'
        '      <attributes><divisions>12</divisions><time><beats>4</beats><beat-type>4</beat-type></time>\n'
        '        <clef><sign>G</sign><line>2</line></clef></attributes>\n'
        f'      {_note(ident="m1n1", step="C", octave=4, duration=48, voice="1", ntype="whole")}\n'
        '    </measure>'
    )
    m2 = (
        '<measure number="2" id="m2">\n'
        '      <print new-system="yes"/>\n'
        '      <attributes><clef><sign>G</sign><line>2</line></clef></attributes>\n'
        f'      {_rest(12, "1", "quarter")}\n'
        f'      {_note(ident="end2", step="B", alter=-1, octave=3, duration=36, voice="1", ntype="half", dot=True, ties=("stop",))}\n'
        '      <backup><duration>48</duration></backup>\n'
        f'      {_note(ident="start2", step="B", alter=-1, octave=3, duration=12, voice="2", ntype="quarter", ties=("start",))}\n'
        '      <forward><duration>36</duration></forward>\n'
        '      <barline location="right"><bar-style>light-heavy</bar-style></barline>\n'
        '    </measure>'
    )
    m3 = (
        '<measure number="3" id="m3">\n'
        '      <!-- m3 untouched -->\n'
        f'      {_note(ident="m3n1", step="D", octave=4, duration=48, voice="1", ntype="whole")}\n'
        '    </measure>'
    )
    xml = score(f'\n    {m1}\n    {m2}\n    {m3}\n')
    out = reorder_deferred_ties(xml)
    assert out != xml
    assert m1 in out
    assert m3 in out
    root = ET.fromstring(out)
    out_m2 = root.findall('part/measure')[1]
    assert out_m2.get('id') == 'm2'
    children = list(out_m2)
    assert children[0].tag == 'print'
    assert children[1].tag == 'attributes'
    assert children[-1].tag == 'barline'
    note_ids = [n.get('id') for n in out_m2.findall('note')]
    assert note_ids.index('start2') < note_ids.index('end2')
    assert {n.get('id') for n in out_m2.findall('note') if n.get('id')} == {'start2', 'end2'}


def test_fail_closed_on_mid_measure_divisions_change():
    xml = score(
        '<measure number="1" id="m1">'
        '<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>'
        f'{_rest(4, "1", "quarter")}'
        '<attributes><divisions>8</divisions></attributes>'
        f'{_note(ident="end1", step="C", octave=4, duration=24, voice="1", ntype="half", dot=True, ties=("stop",))}'
        '<backup><duration>32</duration></backup>'
        f'{_note(ident="start1", step="C", octave=4, duration=8, voice="2", ntype="quarter", ties=("start",))}'
        '<forward><duration>24</duration></forward>'
        '</measure>'
    )
    assert reorder_deferred_ties(xml) is xml


def test_fail_closed_on_malformed_or_non_partwise_xml():
    bad = '<not-valid'
    assert reorder_deferred_ties(bad) is bad
    timewise = '<score-timewise version="4.0"/>'
    assert reorder_deferred_ties(timewise) is timewise


def test_fail_closed_on_mutual_tie_cycle_and_rejected_by_verovio():
    # Voice 1 ties to Voice 2 at beat 2 (tick 4), AND Voice 2 ties to Voice 1 at beat 4 (tick 12).
    xml = score(
        '<measure number="1" id="m1">'
        '<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef><sign>G</sign><line>2</line></clef></attributes>'
        f'{_note(ident="v1_s", step="C", octave=4, duration=4, voice="1", ntype="quarter", ties=("start",))}'
        f'{_rest(8, "1", "half")}'
        f'{_note(ident="v1_e", step="G", octave=4, duration=4, voice="1", ntype="quarter", ties=("stop",))}'
        '<backup><duration>16</duration></backup>'
        f'{_rest(4, "2", "quarter")}'
        f'{_note(ident="v2_e", step="C", octave=4, duration=4, voice="2", ntype="quarter", ties=("stop",))}'
        f'{_note(ident="v2_s", step="G", octave=4, duration=4, voice="2", ntype="quarter", ties=("start",))}'
        f'{_rest(4, "2", "quarter")}'
        '</measure>'
    )
    assert reorder_deferred_ties(xml) is xml
    with pytest.raises(ViewerFailure) as exc:
        render(xml)
    assert exc.value.code == 'render_failed'
    assert 'notation warning' in exc.value.reason


@pytest.mark.parametrize('count', [1, 4])
def test_official_verovio_renders_deferred_tie_controls(count):
    xml = score(''.join(deferred_tie_measure(n) for n in range(1, count + 1)))
    result = render(xml)
    assert endpoints(result) == [(f'#start{n}', f'#end{n}') for n in range(1, count + 1)]
    assert result['page_count'] == len(result['pages']) >= 1


def test_enharmonic_backward_cross_voice_tie():
    xml = score(
        '<measure number="1" id="m1">'
        '<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef><sign>G</sign><line>2</line></clef></attributes>'
        f'{_rest(4, "1", "quarter")}'
        f'{_note(ident="end_gb", step="G", alter=-1, octave=4, duration=12, voice="1", ntype="half", dot=True, ties=("stop",))}'
        '<backup><duration>16</duration></backup>'
        f'{_note(ident="start_fs", step="F", alter=1, octave=4, duration=4, voice="2", ntype="quarter", ties=("start",))}'
        '<forward><duration>12</duration></forward>'
        '</measure>'
    )
    result = render(xml)
    assert endpoints(result) == [('#start_fs', '#end_gb')]


def test_chained_three_voice_backward_ties():
    # Voice 3 -> Voice 2 at beat 2, Voice 2 -> Voice 1 at beat 3; XML serializes V1, V2, V3.
    xml = score(
        '<measure number="1" id="m1">'
        '<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef><sign>G</sign><line>2</line></clef></attributes>'
        f'{_rest(8, "1", "half")}'
        f'{_note(ident="v1_end", step="E", octave=4, duration=8, voice="1", ntype="half", ties=("stop",))}'
        '<backup><duration>16</duration></backup>'
        f'{_rest(4, "2", "quarter")}'
        f'{_note(ident="v2_mid", step="E", octave=4, duration=4, voice="2", ntype="quarter", ties=("stop", "start"))}'
        '<forward><duration>8</duration></forward>'
        '<backup><duration>16</duration></backup>'
        f'{_note(ident="v3_start", step="E", octave=4, duration=4, voice="3", ntype="quarter", ties=("start",))}'
        '<forward><duration>12</duration></forward>'
        '</measure>'
    )
    result = render(xml)
    assert set(endpoints(result)) == {('#v3_start', '#v2_mid'), ('#v2_mid', '#v1_end')}


def _mei_staff_layer(mei_text, note_id):
    mei = ET.fromstring(mei_text)
    xid = '{http://www.w3.org/XML/1998/namespace}id'
    parents = {c: p for p in mei.iter() for c in p}
    by_id = {e.get(xid): e for e in mei.iter() if e.get(xid)}
    node = by_id[note_id]
    staff = layer = None
    while node is not None:
        tag = node.tag.rsplit('}', 1)[-1]
        if tag == 'layer' and layer is None:
            layer = node.get('n')
        elif tag == 'staff' and staff is None:
            staff = node.get('n')
        node = parents.get(node)
    return staff, layer


def test_grand_staff_lh_backward_tie_preserves_staff_and_layer():
    # RH voice 1 on staff 1; LH voices 5 and 6 on staff 2 with voice 6 -> voice 5.
    xml = score(
        '<measure number="1" id="m1">'
        '<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>'
        '<staves>2</staves>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        f'{_note(ident="rh_v1", step="E", octave=5, duration=16, voice="1", ntype="whole", staff="1")}'
        '<backup><duration>16</duration></backup>'
        f'{_rest(4, "5", "quarter", staff="2")}'
        f'{_note(ident="lh_end", step="C", octave=3, duration=12, voice="5", ntype="half", dot=True, staff="2", ties=("stop",))}'
        '<backup><duration>16</duration></backup>'
        f'{_note(ident="lh_start", step="C", octave=3, duration=4, voice="6", ntype="quarter", staff="2", ties=("start",))}'
        '<forward><duration>12</duration></forward>'
        '</measure>'
    )
    result = render(xml)
    assert endpoints(result) == [('#lh_start', '#lh_end')]
    assert _mei_staff_layer(result['mei'], 'rh_v1') == ('1', '1')
    assert _mei_staff_layer(result['mei'], 'lh_start') == ('2', '6')
    assert _mei_staff_layer(result['mei'], 'lh_end') == ('2', '5')


def test_cross_staff_piano_backward_tie_with_independent_rh_voice_preserves_staff_and_layer():
    # RH voice 1 on staff 1 is independent; RH voice 2 on staff 1 receives tie from LH voice 5 on staff 2.
    xml = score(
        '<measure number="1" id="m1">'
        '<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>'
        '<staves>2</staves>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        f'{_note(ident="rh_v1", step="G", octave=5, duration=16, voice="1", ntype="whole", staff="1")}'
        '<backup><duration>16</duration></backup>'
        f'{_rest(4, "2", "quarter", staff="1")}'
        f'{_note(ident="rh_end", step="C", octave=4, duration=12, voice="2", ntype="half", dot=True, staff="1", ties=("stop",))}'
        '<backup><duration>16</duration></backup>'
        f'{_note(ident="lh_start", step="C", octave=4, duration=4, voice="5", ntype="quarter", staff="2", ties=("start",))}'
        '<note><rest/><duration>12</duration><voice>5</voice><type>half</type><dot/><staff>2</staff></note>'
        '</measure>'
    )
    result = render(xml)
    assert endpoints(result) == [('#lh_start', '#rh_end')]
    assert _mei_staff_layer(result['mei'], 'rh_v1') == ('1', '1')
    assert _mei_staff_layer(result['mei'], 'rh_end') == ('1', '2')
    assert _mei_staff_layer(result['mei'], 'lh_start') == ('2', '5')


def test_cross_staff_piano_without_independent_staff1_voice_fails_closed():
    # Moving staff-2 voice before the only staff-1 voice would trigger Verovio's
    # !m_currentLayer bug (placing lh_start onto staff 1), so fail closed instead.
    xml = score(
        '<measure number="1" id="m1">'
        '<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>'
        '<staves>2</staves>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        f'{_rest(4, "1", "quarter", staff="1")}'
        f'{_note(ident="rh_end", step="C", octave=4, duration=12, voice="1", ntype="half", dot=True, staff="1", ties=("stop",))}'
        '<backup><duration>16</duration></backup>'
        f'{_note(ident="lh_start", step="C", octave=4, duration=4, voice="2", ntype="quarter", staff="2", ties=("start",))}'
        '<note><rest/><duration>12</duration><voice>2</voice><type>half</type><dot/><staff>2</staff></note>'
        '</measure>'
    )
    assert reorder_deferred_ties(xml) is xml
    with pytest.raises(ViewerFailure) as exc:
        render(xml)
    assert exc.value.code == 'render_failed'
    assert 'notation warning' in exc.value.reason


def test_mixed_deferred_and_genuinely_open_tie_still_fails_warning_gate():
    xml = score(
        '<measure number="1" id="m1">'
        '<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef><sign>G</sign><line>2</line></clef></attributes>'
        f'{_rest(4, "1", "quarter")}'
        f'{_note(ident="end1", step="B", alter=-1, octave=3, duration=8, voice="1", ntype="half", ties=("stop",))}'
        f'{_note(ident="open1", step="D", octave=5, duration=4, voice="1", ntype="quarter", ties=("start",))}'
        '<backup><duration>16</duration></backup>'
        f'{_note(ident="start1", step="B", alter=-1, octave=3, duration=4, voice="2", ntype="quarter", ties=("start",))}'
        '<forward><duration>12</duration></forward>'
        '</measure>'
    )
    with pytest.raises(ViewerFailure) as exc:
        render(xml)
    assert exc.value.code == 'render_failed'
    assert 'notation warning' in exc.value.reason


def test_simultaneous_cross_measure_and_intra_measure_backward_tie():
    xml = score(
        '<measure number="1" id="m1">'
        '<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef><sign>G</sign><line>2</line></clef></attributes>'
        f'{_note(ident="cm_start", step="G", octave=4, duration=16, voice="1", ntype="whole", ties=("start",))}'
        '</measure>'
        '<measure number="2" id="m2">'
        f'{_note(ident="cm_end", step="G", octave=4, duration=4, voice="1", ntype="quarter", ties=("stop",))}'
        f'{_note(ident="iv_end", step="C", octave=4, duration=12, voice="1", ntype="half", dot=True, ties=("stop",))}'
        '<backup><duration>16</duration></backup>'
        f'{_note(ident="iv_start", step="C", octave=4, duration=4, voice="2", ntype="quarter", ties=("start",))}'
        '<forward><duration>12</duration></forward>'
        '</measure>'
    )
    result = render(xml)
    assert set(endpoints(result)) == {('#cm_start', '#cm_end'), ('#iv_start', '#iv_end')}


def test_reordered_measure_preserves_layers_stems_and_clef():
    xml = score(
        '<measure number="1" id="m1">'
        '<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef><sign>G</sign><line>2</line></clef></attributes>'
        f'{_rest(4, "1", "quarter")}'
        f'{_note(ident="v1_end", step="B", octave=4, duration=12, voice="1", ntype="half", dot=True, stem="up", ties=("stop",))}'
        '<backup><duration>16</duration></backup>'
        f'{_note(ident="v2_start", step="B", octave=4, duration=4, voice="2", ntype="quarter", stem="down", ties=("start",))}'
        '<forward><duration>12</duration></forward>'
        '</measure>'
    )
    result = render(xml)
    assert endpoints(result) == [('#v2_start', '#v1_end')]
    mei = ET.fromstring(result['mei'])
    xid = '{http://www.w3.org/XML/1998/namespace}id'
    by_id = {e.get(xid): e for e in mei.iter() if e.get(xid)}
    assert by_id['v1_end'].get('stem.dir') == 'up'
    assert by_id['v2_start'].get('stem.dir') == 'down'
    assert 'clef' in result['svg']
