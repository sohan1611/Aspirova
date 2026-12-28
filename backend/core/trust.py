"""Allowlisted public descriptions for the Trust Center."""

EMPLOYER = "Employer career pages through a hiring system"
PUBLIC = "Public institution"
COMPETITION = "Competition platform"
ORGANISER = "Event organiser"
AGGREGATOR = "Job board or aggregator"
COMMUNITY = "Community list"

# Never echo a source label or URL from operations data into the public response.
SOURCES = {
    "amazon": (
        "Amazon Jobs",
        EMPLOYER,
        "Amazon career listings",
        "Search covers only part of the hiring site.",
    ),
    "ashby": (
        "Ashby",
        EMPLOYER,
        "Configured employer career pages",
        "Coverage depends on the employer boards we know about.",
    ),
    "greenhouse": (
        "Greenhouse",
        EMPLOYER,
        "Configured employer career pages",
        "Coverage depends on the employer boards we know about.",
    ),
    "keka": (
        "Keka",
        EMPLOYER,
        "Configured employer career pages",
        "Coverage depends on the employer boards we know about.",
    ),
    "lever": (
        "Lever",
        EMPLOYER,
        "Configured employer career pages",
        "Coverage depends on the employer boards we know about.",
    ),
    "recruitee": (
        "Recruitee",
        EMPLOYER,
        "Configured employer career pages",
        "Coverage depends on the employer boards we know about.",
    ),
    "smartrecruiters": (
        "SmartRecruiters",
        EMPLOYER,
        "Configured employer career pages",
        "Coverage depends on the employer boards we know about.",
    ),
    "workable": (
        "Workable",
        EMPLOYER,
        "Configured employer career pages",
        "Coverage depends on the employer boards we know about.",
    ),
    "workday": (
        "Workday",
        EMPLOYER,
        "Searches on configured employer career pages",
        "Workday often refuses requests from our crawler's servers.",
    ),
    "meity_careers": (
        "MeitY",
        PUBLIC,
        "Ministry career notices",
        "New notices can appear between crawls.",
    ),
    "nic_dii": (
        "Digital India Internship",
        PUBLIC,
        "National Informatics Centre internship notices",
        "Application windows follow the published notice.",
    ),
    "drdo": (
        "DRDO",
        PUBLIC,
        "Defence research recruitment and internship notices",
        "Some labs publish their own notices.",
    ),
    "nec_internships": (
        "North Eastern Council",
        PUBLIC,
        "Council internship notices",
        "New notices can appear between crawls.",
    ),
    "isro": (
        "ISRO",
        PUBLIC,
        "Space research career notices",
        "Some centres publish their own notices.",
    ),
    "devfolio": (
        "Devfolio",
        COMPETITION,
        "Public hackathon listings",
        "Coverage is limited to the listings the platform returns.",
    ),
    "devpost": (
        "Devpost",
        COMPETITION,
        "Public hackathon listings",
        "Coverage is limited to the listings the platform returns.",
    ),
    "hackerearth": (
        "HackerEarth",
        COMPETITION,
        "Public challenges and hackathons",
        "Coverage is limited to the listings the platform returns.",
    ),
    "unstop": (
        "Unstop",
        COMPETITION,
        "Public competitions, hackathons and roles",
        "Coverage is limited to the listings the platform returns.",
    ),
    "curated_events": (
        "Organisers' own event pages",
        ORGANISER,
        "Events we add after a person has checked the official page",
        "Only a few events are covered.",
    ),
    "arbeitnow": (
        "Arbeitnow",
        AGGREGATOR,
        "Recent roles from the public feed",
        "Older listings can drop out of the feed while still open.",
    ),
    "himalayas": (
        "Himalayas",
        AGGREGATOR,
        "Recent remote roles from the public feed",
        "Older listings can drop out of the feed while still open.",
    ),
    "jobicy": (
        "Jobicy",
        AGGREGATOR,
        "Recent remote roles from the public feed",
        "Older listings can drop out of the feed while still open.",
    ),
    "remoteok": (
        "Remote OK",
        AGGREGATOR,
        "Recent remote roles from the public feed",
        "Older listings can drop out of the feed while still open.",
    ),
    "github_lists": (
        "GitHub community lists",
        COMMUNITY,
        "Roles shared in public community lists",
        "Links can stay on a list after applications close.",
    ),
}
