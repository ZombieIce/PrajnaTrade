"""The reserved named-ETF Validation operator seam.

Kept separate from the Discovery consumer. The locked implementation stays
with the owner of private named source internals; no raw view escapes.
"""

from prajna_core.data.etf_personal_dataset import (
    read_personal_validation_projection as read_personal_validation_projection,
)
