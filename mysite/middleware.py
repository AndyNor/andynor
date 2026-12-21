from django.http import HttpResponseRedirect, HttpResponseForbidden
from datetime import timedelta, datetime
from django.utils import timezone
from django.contrib import messages
from django.conf import settings
from django.contrib.sessions.models import Session
from mysite.site_wide_functions import get_client_ip, get_client_agent
from mysite.models import Counter
from mysite.visitor_counter import normalize_visitor_agent, should_skip_visitor_agent
from django.middleware import csrf
from django.utils.deprecation import MiddlewareMixin


def _is_countable_page_request(request):
	"""True for a normal browser GET of an HTML page."""
	if request.method != 'GET':
		return False
	if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
		return False

	accept = request.headers.get('Accept', '') or ''
	if 'application/json' in accept and 'text/html' not in accept:
		return False

	path = request.path or ''
	if path.startswith(('/static/', '/media/', '/articles/')):
		return False
	if path in ('/rss/', '/rss', '/robots.txt'):
		return False
	if path.startswith('/money/account/') and path.rstrip('/').endswith('/transactions'):
		return False
	return True


class CountVisitor(MiddlewareMixin):
	def process_request(self, request):
		if not _is_countable_page_request(request):
			return None
		if request.session.get('visit_counted'):
			return None

		agent = normalize_visitor_agent(get_client_agent(request))
		if should_skip_visitor_agent(agent):
			request.session['visit_counted'] = True
			return None

		ip = get_client_ip(request)
		if ip:
			seen_recently = Counter.objects.filter(
				time__gte=timezone.now() - timedelta(days=7),
				ip=ip,
				agent=agent,
			).exists()
			if not seen_recently:
				Counter.objects.create(ip=ip, agent=agent)

		request.session['visit_counted'] = True
		return None


class HTTPSRedirect(MiddlewareMixin):
	@staticmethod
	def _forwarded_proto_rfc7239(request):
		"""Parse proto= from Forwarded header (RFC 7239), e.g. 'proto=https;host=...'."""
		raw = request.META.get('HTTP_FORWARDED')
		if not raw:
			return None
		for segment in str(raw).split(','):
			for part in segment.split(';'):
				part = part.strip()
				low = part.lower()
				if low.startswith('proto='):
					return part.split('=', 1)[1].strip().strip('"').lower()
		return None

	@staticmethod
	def _effectively_https(request):
		"""True when the original client used HTTPS (TLS may terminate at nginx)."""
		if request.is_secure():
			return True
		proto = request.META.get('HTTP_X_FORWARDED_PROTO', '')
		if proto:
			# Multiple proxies may send "http, https" — use the outermost (last) value.
			parts = [p.strip().lower() for p in str(proto).split(',') if p.strip()]
			if parts and parts[-1] == 'https':
				return True
		if str(request.META.get('HTTP_X_FORWARDED_SSL', '')).lower() == 'on':
			return True
		if str(request.META.get('HTTP_X_FORWARDED_PROTOCOL', '')).lower() == 'ssl':
			return True
		fp = HTTPSRedirect._forwarded_proto_rfc7239(request)
		if fp == 'https':
			return True
		return False

	def process_request(self, request):
		if not getattr(settings, 'FORCE_HTTPS_REDIRECT_IN_DJANGO', True):
			return None
		if request.get_full_path() == "/rss/":
			return None
		if self._effectively_https(request):
			return None
		if getattr(settings, 'SESSION_COOKIE_SECURE', True):
			request_url = request.build_absolute_uri(request.get_full_path())
			if request_url.startswith('http://'):
				secure_url = request_url.replace('http://', 'https://', 1)
				return HttpResponseRedirect(secure_url)
		return None


class SessionCleanup(MiddlewareMixin):
	def process_request(self, request):
		Session.objects.filter(expire_date__lte=datetime.now()).delete()


class SecurityHeaders(MiddlewareMixin):
	def process_response(self, request, response):
		#csrf_token = csrf.get_token(request)
		#add -Report-Only for testing
		#CSP is now added using a standardized middleware
		#response['Content-Security-Policy'] = "default-src 'self'; style-src 'unsafe-inline' 'self'; script-src 'nonce-%s' 'self' https://www.youtube.com https://s.ytimg.com https://www.youtube-nocookie.com; frame-src 'self' https://www.youtube.com https://www.youtube-nocookie.com" % (csrf_token)
		#response['X-Content-Type-Options'] = "nosniff"
		#response['Cache-Control'] = "max-age=0, no-cache, no-store"
		response['XYZ'] = "Dude, I don't know"

		#certificate_pin_current = 'pin-sha256="ntaa4dzdzEmjCVMrlFOJTlfUQJKu3LoMqi1qlyCjoek=";'
		#certificate_backup1 = 'pin-sha256="orne4NMB+gRZ5FIMhpzlzLZQ/M6Xk6ml0Fd/c6qp2lQ=";'
		#certificate_backup2 = 'pin-sha256="181NMJKq1c28dYCENy2lsu33dkifRayer4wlWhYAoRg=";'
		#certificate_backup3 = 'pin-sha256="UqUz4zdTsFhzr9rFnCxsyDY0CegeJ80izAudW9HIgNo=";'

		# add -Report-Only for testing
		#response['Public-Key-Pins'] = "%s %s %s %s max-age=5184000;" % (certificate_pin_current, certificate_backup1, certificate_backup2, certificate_backup3)

		noCachePaths = ("/money/", "/profiles/", "/statistics/", "/stocks/")
		if any (path in request.path for path in noCachePaths):
			response['Cache-Control'] = "private, no-store, no-cache"
		return response


