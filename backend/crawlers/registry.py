"""Every crawl source, by adapter key.

The key is the same string as ``sources.adapter_key`` and
``companies.ats_type`` (Doc 04 sec 11). Adding a source means writing one
adapter module and adding one entry here; the crawl and ingest code does not
change (Doc 02 sec 3.3, Doc 04 sec 3).
"""

from crawlers.amazon import AmazonAdapter
from crawlers.arbeitnow import ArbeitnowAdapter
from crawlers.ashby import AshbyAdapter
from crawlers.curated_events import CuratedEventsAdapter
from crawlers.devfolio import DevfolioAdapter
from crawlers.devpost import DevpostAdapter
from crawlers.drdo import DrdoAdapter
from crawlers.github_lists import GithubListsAdapter
from crawlers.greenhouse import GreenhouseAdapter
from crawlers.hackerearth import HackerEarthAdapter
from crawlers.himalayas import HimalayasAdapter
from crawlers.isro import IsroAdapter
from crawlers.jobicy import JobicyAdapter
from crawlers.keka import KekaAdapter
from crawlers.lever import LeverAdapter
from crawlers.meity import MeityCareersAdapter
from crawlers.nec import NecInternshipsAdapter
from crawlers.nic_dii import NicDiiAdapter
from crawlers.recruitee import RecruiteeAdapter
from crawlers.remoteok import RemoteOkAdapter
from crawlers.smartrecruiters import SmartRecruitersAdapter
from crawlers.unstop import UnstopAdapter
from crawlers.workable import WorkableAdapter
from crawlers.workday import WorkdayAdapter

# adapter_key (sources.adapter_key, companies.ats_type - same string, Doc
# 04 sec 11) -> adapter class, for the per-company ATS sources. Adding a
# source is adding one entry here plus an adapter module; the crawl/ingest
# pipeline itself never changes (Doc 02 sec 3.3, Doc 04 sec 3).
ATS_ADAPTERS: dict[str, type] = {
    "amazon": AmazonAdapter,
    "greenhouse": GreenhouseAdapter,
    "recruitee": RecruiteeAdapter,
    "workable": WorkableAdapter,
    "keka": KekaAdapter,
    "lever": LeverAdapter,
    "ashby": AshbyAdapter,
    "smartrecruiters": SmartRecruitersAdapter,
    "workday": WorkdayAdapter,
}


# adapter_key -> adapter class, for aggregator sources (Doc 04 sec 1: a
# secondary, best-effort tier - never the foundation). Unlike an ATS
# source, one fetch spans many different companies (crawl_aggregator in
# runner.py), so these are dispatched separately from ATS_ADAPTERS.
AGGREGATOR_ADAPTERS: dict[str, type] = {
    "arbeitnow": ArbeitnowAdapter,
    "devfolio": DevfolioAdapter,
    "devpost": DevpostAdapter,
    "hackerearth": HackerEarthAdapter,
    "himalayas": HimalayasAdapter,
    "jobicy": JobicyAdapter,
    "remoteok": RemoteOkAdapter,
    "unstop": UnstopAdapter,
    "github_lists": GithubListsAdapter,
    "meity_careers": MeityCareersAdapter,
    "nic_dii": NicDiiAdapter,
    "drdo": DrdoAdapter,
    "nec_internships": NecInternshipsAdapter,
    "isro": IsroAdapter,
    "curated_events": CuratedEventsAdapter,
}
