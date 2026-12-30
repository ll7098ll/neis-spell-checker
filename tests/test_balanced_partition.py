"""Cross-check word-balanced F8 plans against every legal cut in small documents."""
from itertools import combinations

import pytest

from saenggibu_checker import scan_partition as sp
from saenggibu_checker.models import CellRecord


def rows(lines):
    return [(CellRecord(str(i), text), text) for i, text in enumerate(lines)]


def ranges(n, stops):
    cuts = (0, *stops, n)
    return [sp.Slice(a, b, max(0, a - 1), min(n, b + 1)) for a, b in zip(cuts, cuts[1:])]


def workloads(entries, plan, contexts):
    return [
        sum(len(t.split()) for _, t in entries[p.first:p.end])
        + sum(len(t.split()) for t in contexts.get(p.first, ()))
        for p in plan
    ]


def score(counts, delay):
    return max(words + k * delay for k, words in enumerate(counts)), sum(counts)


def reference_context(entries):
    """Use the original two-pass lookup, independently of the scheduling cost table."""
    forms = [sp._spacing_forms(text) for _, text in entries]
    first = ({}, {})
    for i, pair in enumerate(forms):
        for lookup, keys in zip(first, pair):
            for key in keys:
                lookup.setdefault(key, i)

    def replay(plan):
        result = {}
        for p in plan:
            origins = set()
            for pair in forms[p.first:p.end]:
                for mode, terms in enumerate(pair):
                    for key in terms:
                        if first[1 - mode].get(key, p.first) < p.first:
                            origins.add(min(first[0][key], first[1][key]))
            result[p.first] = [entries[i][1] for i in sorted(origins)]
        return result

    return replay


@pytest.mark.parametrize("lanes,delay", [(2, 0), (3, 0), (3, 8), (3, 55)])
def test_matches_brute_force_peak_and_minimum_total_without_changing_input(lanes, delay):
    forms = ("입체 도형을", "밤하늘을", "원과 직선을", "입체도형과", "밤 하늘에서", "입체 도형은")
    data = rows(f"{forms[i % len(forms)]} " + "함께 " * (i % 5) + "관찰함." for i in range(24))
    original = [(id(rec), rec.text, line) for rec, line in data]
    reference = reference_context(data)
    plans = (ranges(len(data), cuts) for cuts in combinations(range(1, len(data)), lanes - 1))
    expected = min(score(workloads(data, plan, reference(plan)), delay) for plan in plans)

    plan, context = sp.compact_plan(data, lanes, startup_words=delay)
    assert len(plan) == lanes
    assert plan == ranges(len(data), [part.stop for part in plan[:-1]])
    assert context == reference(plan)
    assert score(workloads(data, plan, context), delay) == expected
    assert [(id(rec), rec.text, line) for rec, line in data] == original


@pytest.mark.parametrize("a,b", [("입체 도형", "입체도형"), ("입체도형", "입체 도형")])
def test_earliest_spelling_is_replayed_even_after_opposite_form_is_seen(a, b):
    data = rows([a + "을 관찰함.", b + "을 살펴봄.", "준비.", "설명.", a + "을 확인함.", "완료."])
    plan = ranges(len(data), [3])
    context = sp.spacing_context(data, plan)
    assert context == {0: [], 2: [data[0][1]]}
    # With B already in the left overlap, its original source is present.
    plan = ranges(len(data), [2])
    assert sp.spacing_context(data, plan) == reference_context(data)(plan)


def test_class_sized_document_keeps_all_paragraphs_and_reduces_the_peak_with_late_context():
    texts = []
    for i in range(209):
        if i < 16:
            label = f"가{i:02} 항목"
        elif i >= 193:
            label = f"가{i - 193:02}항목을"
        else:
            label = "관찰한 내용을"
        texts.append(label + " " + "설명하고 " * (8 + i % 3) + "기록함.")
    data = rows(texts)
    previous = sp.partition(data, 6)
    plan, context = sp.compact_plan(data, 6, startup_words=5)
    assert len(plan) == 6
    assert [i for p in plan for i in range(p.start, p.stop)] == list(range(len(data)))
    reference = reference_context(data)
    assert context == reference(plan)
    before = workloads(data, previous, reference(previous))
    after = workloads(data, plan, reference(plan))
    assert score(after, 5)[0] < score(before, 5)[0]


@pytest.mark.parametrize("texts,lanes", [
    ([], 2),
    (["첫 문장.", "마지막 문장."], 2),
    (["가 " * (i + 1) for i in range(30)], 1),
    (["같은 길이의 문단."] * 48, 3),
    (["가" * (340 + i) for i in range(48)], 3),
    (["표제 " + "가" * (340 + i) for i in range(48)], 3),
    (["긴 문서 " + str(i) for i in range(700)], 6),
])
def test_preserves_original_plan_for_fallback_inputs(monkeypatch, texts, lanes):
    data = rows(texts)
    monkeypatch.setattr(sp, "_word_loads", lambda *args: pytest.fail("unexpected quadratic table"))
    assert sp.compact_plan(data, lanes, startup_words=32)[0] == sp.partition(data, lanes)


def test_invalid_configuration():
    with pytest.raises(ValueError):
        sp.compact_plan([], 0)
    with pytest.raises(ValueError):
        sp.compact_plan([], 1, startup_words=-1)


def context_rows(first, later):
    return rows([first] + ["연습을 마침. " * 5] * 10 + [later])


@pytest.mark.parametrize("a,b", [("입체 도형", "입체도형"), ("입체도형", "입체 도형")])
def test_compact_replays_first_complete_sentence_in_same_paragraph_cycle(a, b):
    first = f"{a}을 살펴봄."
    text = f"준비함. {first} {b}과 비교함. {a}에 대해 이야기함."
    data = context_rows(text, f"{a}의 특징을 발표함.")
    plan, context = sp.compact_plan(data, 2)
    assert context[plan[-1].first] == [first]
    assert sp.spacing_context(data, plan)[plan[-1].first] == [text]
    assert [data[i][1] for p in plan for i in range(p.start, p.stop)] == [t for _, t in data]


@pytest.mark.parametrize("first", [
    "‘이야기함.’이라고 말함. 입체 도형을 관찰함.",
    "모형(제1호)을 정리함. 입체 도형을 관찰함.",
    "2026. 3. 2. 시작함. 입체 도형을 관찰함.",
    "발표함.입체 도형을 관찰함.",
    "시작함. 입체 도형을 관찰",
    "시작함... 입체 도형을 관찰함.",
])
def test_ambiguous_boundary_keeps_whole_source_for_replay(first):
    plan, context = sp.compact_plan(context_rows(first, "입체도형과 비교함."), 2)
    assert context[plan[-1].first] == [first]


def test_compact_replay_uses_original_sentence_order_once_per_sentence():
    first = "밤 하늘을 관찰함. 간식을 먹음. 입체  도형과 일상 생활을 살펴봄."
    plan, context = sp.compact_plan(context_rows(first, "일상생활에 입체도형과 밤하늘을 그려 봄."), 2)
    assert context[plan[-1].first] == ["밤 하늘을 관찰함.", "입체  도형과 일상 생활을 살펴봄."]


def test_compact_plan_load_table_matches_every_dispatched_range():
    data = rows(
        "준비를 마침. " + ("입체 도형을" if i == 0 else "입체도형을" if i > 32 else "대상을")
        + " 관찰함. " + "정리하고 " * (i % 5) + "발표함."
        for i in range(48)
    )
    plan, context = sp.compact_plan(data, 3, startup_words=4)
    assert len(plan) == 3 and plan[0].start == 0 and plan[-1].stop == len(data)
    assert context[plan[-1].first] == ["입체 도형을 관찰함."]
    sources, units = sp._compact_sources(data)
    loads = sp._word_loads([len(t.split()) for _, t in data], sources,
                           context_words=[len(t.split()) for _, t in units], parents=[i for i, _ in units])
    assert workloads(data, plan, context) == [loads[p.start][p.stop] for p in plan]
    assert sp.compact_plan(data, 1) == (sp.partition(data, 1), {})
    assert sp.compact_plan([], 3) == ([], {})


def test_many_replay_sentences_in_one_early_paragraph_never_make_negative_offsets():
    first = "밤 하늘을 관찰함. 다른 활동도 함. 입체 도형을 살펴봄."
    data = rows([first, "설명함.", "밤하늘과 입체도형을 비교함."])
    plan, context = sp.compact_plan(data, 3)
    assert plan[-1].first == 1 and context[1] == [first]
    sources, units = sp._compact_sources(data)
    loads = sp._word_loads([len(t.split()) for _, t in data], sources,
                           context_words=[len(t.split()) for _, t in units], parents=[i for i, _ in units])
    assert workloads(data, plan, context)[-1] == loads[2][3]
