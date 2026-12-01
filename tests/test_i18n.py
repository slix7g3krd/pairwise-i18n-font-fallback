import pytest
import full.i18n as mod

CASES = [
    ("i18n_layout_measure", (1,)),
    ("i18n_bidi_split", (1,)),
    ("i18n_bundle_blocking", (1,)),
    ("i18n_format_unify", (1,)),
    ("i18n_icon_mirror", (1,)),
    ("i18n_font_chain", (1,)),
    ("load_i18n", (1,)),
    ("build_i18n", (1,)),
    ("render_i18n", (1,)),
    ("validate_i18n", (1,)),
    ("metrics_i18n", (1,)),
    ("audit_i18n", (1,)),
    ("fallback_i18n", (1,)),
    ("determinism_i18n", (1,)),
    ("replay_i18n", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
