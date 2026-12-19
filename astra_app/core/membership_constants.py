from enum import StrEnum

# Bounds for free-text membership and committee input, several of which end up in outgoing emails.
MEMBERSHIP_LONG_TEXT_MAX_LENGTH = 5000
MEMBERSHIP_SHORT_TEXT_MAX_LENGTH = 255


class MembershipCategoryCode(StrEnum):
    individual = "individual"
    mirror = "mirror"
    sponsorship = "sponsorship"
