from mas.dependency_records import DependencyIndex


def node(stage, *, logical=None, parent=None):
    return {'id': stage, 'data': {'stage_id': stage, 'member_of': parent,
                                 'definition': {'logical_stage_id': logical} if logical else {}}}


def test_current_handoff_does_not_rewrite_immutable_round_one_dependencies():
    draft, review = node('draft'), node('review')
    second_draft, second_review = node('draft_l123_r2', logical='draft'), node('review_l123_r2', logical='review')
    final = node('final')
    graph = {'loops': [{'id': 'docs', 'driver': 'draft', 'reviewers': ['review']}]}
    index = DependencyIndex([draft, review, second_draft, second_review, final], graph)
    assert index.latest['draft'] is second_draft
    assert index.predecessor(final, 'review') is second_review
    assert index.predecessor(second_draft, 'review') is review
    assert index.predecessor(review, 'draft') is draft
    assert index.predecessor(second_review, 'draft_l123_r2') is second_draft


def test_external_loop_dependencies_follow_the_latest_closed_handoff():
    a, a2 = node('a'), node('a_r2', logical='a')
    b2 = node('b_r2', logical='b')
    graph = {'loops': [{'id': 'one', 'driver': 'a', 'reviewers': ['review_a']}, {'id': 'two', 'driver': 'b', 'reviewers': ['review_b']}]}
    index = DependencyIndex([a, a2, b2, node('member', logical='a', parent='team')], graph)
    assert index.predecessor(b2, 'a') is a2
    assert 'member' not in index.latest
