"""Shared rules for which User-Agents the visitor counter stores."""

from mysite.models import Counter

SKIP_AGENT_SUBSTRINGS = (
	'bot',
	'spider',
	'crawler',
	'feedly',
	'feedfetcher',
	'feeddler',
	'tiny tiny rss',
	'facebookexternalhit',
	'meta-externalagent',
	'whatsapp',
	'telegrambot',
	'slackbot',
	'discordbot',
	'twitterbot',
	'linkedinbot',
	'embedly',
	'skypeuripreview',
	'googleother',
	'mediapartners-google',
	'appengine-google',
	'claude',
	'anthropic',
	'gptbot',
	'chatgpt',
	'openai',
	'python-requests',
	'python-urllib',
	'aiohttp',
	'httpx',
	'go-http-client',
	'curl/',
	'wget/',
	'okhttp',
	'axios',
	'scrapy',
	'libwww',
	'java/',
	'apache-httpclient',
	'headless',
	'phantomjs',
	'puppeteer',
	'playwright',
	'censys',
	'palo alto',
	'zgrab',
	'nmap',
	'masscan',
	'nuclei',
	'nikto',
	'sqlmap',
	'phpregexscanner',
	'netcraft',
	'lightpanda',
	'scanner',
	'checker',
	'prefetch proxy',
	'wordpress.com',
	'jetpack',
	'turnitin',
	'grammarly',
	'webkit.networking',
	'iphone os 13_2_3',
)

SKIP_AGENT_PREFIXES = (
	'mozlila',
	'networkingextension/',
	'dalvik/',
)

SKIP_AGENT_EXACT = (
	'mozilla/5.0',
	'mozilla/5.0 (windows nt 10.0; win64; x64) applewebkit/537.36',
)


def normalize_visitor_agent(agent):
	return (agent or '')[:Counter.AGENT_MAX_LENGTH]


def should_skip_visitor_agent(agent):
	"""True when this User-Agent should not be stored as a guest visit."""
	normalized = normalize_visitor_agent(agent).strip()
	if not normalized:
		return True

	lowered = normalized.lower()
	if lowered in SKIP_AGENT_EXACT:
		return True
	if any(lowered.startswith(prefix) for prefix in SKIP_AGENT_PREFIXES):
		return True
	return any(token in lowered for token in SKIP_AGENT_SUBSTRINGS)
