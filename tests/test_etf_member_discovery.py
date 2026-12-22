"""Discovery's member-file projection is only available on an active frozen view."""
import pytest

from prajna_core.data.etf_personal_dataset import DatasetIntakeError, PersonalDatasetView


def test_closed_view_refuses_member_projection_before_selecting_any_layout():
    view = PersonalDatasetView(None, {}, {}, [])
    with pytest.raises(DatasetIntakeError, match="no longer open"):
        view.portfolio_projection()
