"""Election views package — split from the monolithic views_elections module.

All public view functions are re-exported here so that ``core.urls`` can
continue to reference ``views_elections.<view_name>`` unchanged.
"""

from core.views_elections.audit import (
    election_audit_log,
    election_audit_log_api,
    election_public_audit,
    election_public_ballots,
)
from core.views_elections.ballot_verify import ballot_verify
from core.views_elections.detail import (
    election_algorithm,
    election_algorithm_version,
    election_detail,
    election_detail_candidates_api,
    election_detail_page_api,
    elections_api,
    elections_list,
)
from core.views_elections.edit import election_edit
from core.views_elections.reporting import elections_turnout_report, elections_turnout_report_detail_api
from core.views_elections.vote import election_vote, election_vote_api

__all__ = [
    "ballot_verify",
    "election_detail_candidates_api",
    "election_detail_page_api",
    "election_algorithm",
    "election_algorithm_version",
    "election_audit_log",
    "election_audit_log_api",
    "election_detail",
    "election_edit",
    "election_public_audit",
    "election_public_ballots",
    "election_vote",
    "election_vote_api",
    "elections_api",
    "elections_turnout_report",
    "elections_turnout_report_detail_api",
    "elections_list",
]
