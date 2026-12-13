from app import labels


def test_humanize():
    assert labels.humanize("main_brush_jammed") == "Main brush jammed"
    assert labels.humanize("") == ""
    assert labels.humanize(None) == ""


def test_state_families_do_not_overlap():
    families = [labels.CLEANING_STATES, labels.RETURNING_STATES, labels.DOCKED_STATES, labels.REMOTE_STATES]
    for i, a in enumerate(families):
        for b in families[i + 1 :]:
            assert not a & b


def test_every_family_state_has_a_french_label():
    for state in labels.CLEANING_STATES | labels.RETURNING_STATES | labels.DOCKED_STATES | labels.REMOTE_STATES:
        assert state in labels.STATES
