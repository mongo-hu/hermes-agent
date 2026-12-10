"""Presentation polish never reconstructs engineering values."""
from tools.dfm.reporting.fact_document import _ratio_basis


def test_ratio_basis_uses_fixed_denominator_and_unit_without_duplicate_label():
    expression={"op":"divide","args":[{"operand":"wall"},{"operand":"reference"}]}
    aliases={"wall":"柱壁厚度","reference":"邻近主体壁厚"}
    text=_ratio_basis(expression,aliases,str,{"reference":{"value":2.0,"unit":"mm"}})
    assert text.startswith('邻近主体壁厚 ')
    assert '2' in text and 'mm' in text
    assert '基准' not in text


def test_missing_denominator_is_not_reverse_solved_or_filled_with_zero():
    expression={"op":"divide","args":[{"operand":"wall"},{"operand":"reference"}]}
    assert _ratio_basis(expression,{"reference":"邻近主体壁厚"},str,{"reference":{"value":None,"unit":"mm"}})=='邻近主体壁厚'
    assert _ratio_basis({"operand":"angle"},{"angle":"拔模角"},str,{"angle":{"value":-89.4,"unit":"degree"}})==''
