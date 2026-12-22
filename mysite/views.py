from django.shortcuts import render
from django.contrib.auth.decorators import login_required  # shortcut for is_authenticated()
from django.contrib.auth.decorators import permission_required
from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.contrib import messages  # Message system
from django.http import FileResponse, HttpResponseRedirect, JsonResponse, HttpResponseBadRequest
from django.views.decorators.http import require_POST
from functools import wraps
from mysite import backup as site_backup
import os
import tempfile
from django.template import RequestContext
from django.template.loader import render_to_string
from datetime import datetime, timedelta
from django.conf import settings
from django.db.models import Count, Q
import json
from django.contrib.sessions.models import Session
from django.contrib.auth.models import User
from mysite.site_wide_functions import get_previous_page, makeJSON, add_to_log, get_client_ip, safe_referrer
from mysite.models import UserProfile, UserProfileForm, Counter, LoginForm, ResetPasswordForm, SiteLog, VISITOR_COUNTS_CACHE_KEY
from blog.models import Blog, Comment, Category
from mysite.search import get_query
from databases.models import Data as DBobjects
from blog.views import generate_archive_links
from blog.models import Tag  # for displaying tag cloud on front page


def superuser_required(view_func):
	@login_required
	@wraps(view_func)
	def inner(request, *args, **kwargs):
		if not request.user.is_superuser:
			raise PermissionDenied
		return view_func(request, *args, **kwargs)
	return inner


def my_custom_permission_denied_view(request, exception):
	messages.error(request, "Sorry, you don't have permission to perform this action.")
	return render(request, '403.html', {}, status=403)


def user_not_blocked(request):  # return True if not blocked
	threshold = datetime.now() - timedelta(hours=2)
	log_entries = SiteLog.objects.filter(
		ip=get_client_ip(request),
		time__gt=threshold,
		message__contains="Failed attempt at authentication"
	)
	if len(log_entries) > 6:
		return False

	return True


def user_login(request):
	form = LoginForm()
	if request.method == 'POST':
		form = LoginForm(request.POST)
		if form.is_valid():
			if form.cleaned_data:
				if user_not_blocked(request):
					username = request.POST['username']
					password = request.POST['password']
					user = authenticate(username=username, password=password)
					if user != None:
						if user.is_active:
							login(request, user)
							user_name = user.get_full_name()
							if user_name == '':
								user_name = request.user
							messages.success(request, 'You are logged in as %s.' % user_name)
							add_to_log(request, "Successful user authentication")
							return HttpResponseRedirect(get_previous_page(request, 'root'))
						else:
							messages.error(request, 'Your are disabled.')
							add_to_log(request, "Successful user authentication, but account is blocked", 1)
					else:
						messages.error(request, 'I could not verify your identity.')
						log_message = "Failed attempt at authentication (%s)" % username
						add_to_log(request, log_message, 2)
				else:
					messages.error(request, 'I could not verify your identity.')
					log_message = "IP %s was blocked" % get_client_ip(request)
					add_to_log(request, log_message, 1)
	else:
		# Only refresh return URL on GET. After a failed POST, Referer is usually /login/ —
		# do not overwrite the page the user originally wanted.
		request.session['redirect_next'] = safe_referrer(request)

	return render(request, 'login.html', {
		'form': form,
		'db_restored': request.GET.get('db_restored') == '1',
	})


@login_required
def password_change(request):
	user = request.user
	form = ResetPasswordForm(user=user)
	if request.method == 'POST':
		form = ResetPasswordForm(request.POST, user=user)
	if form.is_valid():
		new_password = form.cleaned_data['password']
		user.set_password(new_password)
		user.save()
		add_to_log(request, "Performed a password change", 1)
		messages.success(request, "Your password has been changed!")
		return HttpResponseRedirect(get_previous_page(request, 'root'))

	header_text = "Bytt passordet for %s" % request.user.get_full_name()
	return render(request, 'form_simple.html', {
		'form': form,
		'header': header_text,
	})


def go_back(request):
	return HttpResponseRedirect(get_previous_page(request, 'root'))


def user_logout(request):
	logout(request)
	messages.info(request, 'Your session has been destroyed.')
	return HttpResponseRedirect(safe_referrer(request))


def contact_email(request):
	return render(request, 'email_form.html', {
		'form': 'test',
	})


def rss(request):
	return render(request, 'rss.html', {
		'rss': 'test',
	})


HOME_FEATURED_PAGE_SIZE = 5


HOME_EXCLUDED_CATEGORY_IDS = [5, 10, 11, 12]


def home_categories_queryset():
	"""
	Categories that can be toggled on the home page.
	"""
	public_category_ids = (
		Blog.objects.filter(published=True, linked=True)
		.exclude(category__in=HOME_EXCLUDED_CATEGORY_IDS)
		.values_list('category_id', flat=True)
		.distinct()
	)
	return (
		Category.objects.filter(visible=True)
		.exclude(pk__in=HOME_EXCLUDED_CATEGORY_IDS)
		.filter(pk__in=public_category_ids)
	)


def _home_parse_selected_category_ids(request, allowed_category_ids):
	"""
	Read selected categories from querystring.

	Accepts both:
	- ?cat=1&cat=2 (repeatable param)
	- ?cats=1,2 (comma-separated)

	If neither is provided, defaults to all allowed categories.
	"""
	allowed = set(int(x) for x in allowed_category_ids)

	cat_list = request.GET.getlist('cat')
	cats_csv = request.GET.get('cats')

	has_explicit_selection = bool(cat_list) or (cats_csv is not None)
	if not has_explicit_selection:
		return sorted(list(allowed))

	raw = []
	if cat_list:
		raw.extend(cat_list)
	if cats_csv:
		raw.extend([x.strip() for x in str(cats_csv).split(',') if x.strip()])

	selected = set()
	for x in raw:
		try:
			val = int(x)
		except (TypeError, ValueError):
			continue
		if val in allowed:
			selected.add(val)

	return sorted(list(selected))


def _home_search_q(request):
	return (request.GET.get('q') or '').strip()


def home_featured_blogs_queryset(category_ids=None, search_q=None):
	# on frontpage not special health (5), special (10), school (11) or fun (12)
	base = Blog.objects.exclude(
		category__in=HOME_EXCLUDED_CATEGORY_IDS
	).filter(
		published=True,
		linked=True
	)
	if category_ids is not None:
		if not category_ids:
			return Blog.objects.none()
		base = base.filter(category__in=category_ids)
	if search_q:
		entry_query = get_query(search_q, ['title', 'content'])
		if entry_query is None:
			return Blog.objects.none()
		base = base.filter(entry_query)
	return base.order_by('-origin', '-pk')


def _home_blogs_display_entries(blogs):
	blogs_display = []
	for blog in blogs:
		comments = Comment.objects.filter(page=blog.pk).order_by('-pk')
		blogs_display.append({"content": blog, "comments": comments})
	return blogs_display


def _home_articles_redirect_if_direct_nav(request):
	"""
	These endpoints are designed for XHR/fetch (infinite scroll) and return JSON.
	If a user navigates here directly, redirect to the normal HTML home page.
	"""
	accept = request.headers.get('Accept', '') or ''
	xrw = request.headers.get('X-Requested-With', '') or ''
	if ('application/json' in accept) or (xrw == 'XMLHttpRequest'):
		return None

	q = request.GET.urlencode()
	target = reverse('root')
	if q:
		target = '%s?%s' % (target, q)
	return HttpResponseRedirect(target)


def home_articles_more(request):
	resp = _home_articles_redirect_if_direct_nav(request)
	if resp:
		return resp

	allowed_ids = list(home_categories_queryset().values_list('pk', flat=True))
	selected_category_ids = _home_parse_selected_category_ids(request, allowed_ids)
	search_q = _home_search_q(request)

	origin_s = request.GET.get('before_origin')
	pk_s = request.GET.get('before_pk')
	if not origin_s or not pk_s:
		return HttpResponseBadRequest('missing cursor')
	try:
		cursor_date = datetime.strptime(origin_s, '%Y-%m-%d').date()
		cursor_pk = int(pk_s)
	except (ValueError, TypeError):
		return HttpResponseBadRequest('invalid cursor')

	qs = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(
		Q(origin__lt=cursor_date) | Q(origin=cursor_date, pk__lt=cursor_pk)
	)[:HOME_FEATURED_PAGE_SIZE]
	blogs = list(qs)

	items = []
	for blog in blogs:
		comments = Comment.objects.filter(page=blog.pk).order_by('-pk')
		html = render_to_string(
			'blog_show_post.html',
			{'blog_active': blog, 'comments': comments},
			request=request,
		)
		items.append({'html': html})

	next_cursor = None
	has_more = False
	if blogs:
		last = blogs[-1]
		has_more = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(
			Q(origin__lt=last.origin) | Q(origin=last.origin, pk__lt=last.pk)
		).exists()
		if has_more:
			next_cursor = {
				'before_origin': last.origin.isoformat(),
				'before_pk': last.pk,
			}

	return JsonResponse({
		'items': items,
		'next_cursor': next_cursor,
		'has_more': has_more,
	})


def home_articles_newer(request):
	resp = _home_articles_redirect_if_direct_nav(request)
	if resp:
		return resp

	allowed_ids = list(home_categories_queryset().values_list('pk', flat=True))
	selected_category_ids = _home_parse_selected_category_ids(request, allowed_ids)
	search_q = _home_search_q(request)

	origin_s = request.GET.get('after_origin')
	pk_s = request.GET.get('after_pk')
	if not origin_s or not pk_s:
		return HttpResponseBadRequest('missing cursor')
	try:
		cursor_date = datetime.strptime(origin_s, '%Y-%m-%d').date()
		cursor_pk = int(pk_s)
	except (ValueError, TypeError):
		return HttpResponseBadRequest('invalid cursor')

	qs = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(
		Q(origin__gt=cursor_date) | Q(origin=cursor_date, pk__gt=cursor_pk)
	)[:HOME_FEATURED_PAGE_SIZE]
	blogs = list(qs)

	items = []
	for blog in blogs:
		comments = Comment.objects.filter(page=blog.pk).order_by('-pk')
		html = render_to_string(
			'blog_show_post.html',
			{'blog_active': blog, 'comments': comments},
			request=request,
		)
		items.append({'html': html})

	prev_cursor = None
	has_more = False
	if blogs:
		first = blogs[0]
		has_more = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(
			Q(origin__gt=first.origin) | Q(origin=first.origin, pk__gt=first.pk)
		).exists()
		if has_more:
			prev_cursor = {
				'after_origin': first.origin.isoformat(),
				'after_pk': first.pk,
			}

	return JsonResponse({
		'items': items,
		'prev_cursor': prev_cursor,
		'has_more': has_more,
	})


def home_articles_year(request):
	resp = _home_articles_redirect_if_direct_nav(request)
	if resp:
		return resp

	allowed_ids = list(home_categories_queryset().values_list('pk', flat=True))
	selected_category_ids = _home_parse_selected_category_ids(request, allowed_ids)
	search_q = _home_search_q(request)

	year_s = request.GET.get('year')
	try:
		year = int(year_s)
	except (TypeError, ValueError):
		return HttpResponseBadRequest('invalid year')

	# "First article of the year" in this feed == newest post within that year.
	first_qs = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(origin__year=year)
	first = first_qs.order_by('-origin', '-pk').first()
	if not first:
		return JsonResponse({
			'items': [],
			'next_cursor': None,
			'has_more': False,
		})

	# Limit context to the selected year only.
	newer_qs = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(
		origin__year=year
	).filter(
		Q(origin__gt=first.origin) | Q(origin=first.origin, pk__gt=first.pk)
	).order_by('origin', 'pk')[:3]

	older_qs = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(
		origin__year=year
	).filter(
		Q(origin__lt=first.origin) | Q(origin=first.origin, pk__lt=first.pk)
	).order_by('-origin', '-pk')[:3]

	blogs = list(newer_qs) + [first] + list(older_qs)
	blogs.sort(key=lambda b: (b.origin, b.pk), reverse=True)

	items = []
	for blog in blogs:
		comments = Comment.objects.filter(page=blog.pk).order_by('-pk')
		html = render_to_string(
			'blog_show_post.html',
			{'blog_active': blog, 'comments': comments},
			request=request,
		)
		items.append({'html': html})

	next_cursor = None
	has_more = False
	last = blogs[-1]
	has_more = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(
		Q(origin__lt=last.origin) | Q(origin=last.origin, pk__lt=last.pk)
	).exists()
	if has_more:
		next_cursor = {
			'before_origin': last.origin.isoformat(),
			'before_pk': last.pk,
		}

	return JsonResponse({
		'items': items,
		'next_cursor': next_cursor,
		'has_more': has_more,
	})


def home_articles_month(request):
	resp = _home_articles_redirect_if_direct_nav(request)
	if resp:
		return resp

	allowed_ids = list(home_categories_queryset().values_list('pk', flat=True))
	selected_category_ids = _home_parse_selected_category_ids(request, allowed_ids)
	search_q = _home_search_q(request)

	year_s = request.GET.get('year')
	month_s = request.GET.get('month')
	try:
		year = int(year_s)
		month = int(month_s)
	except (TypeError, ValueError):
		return HttpResponseBadRequest('invalid year/month')
	if month < 1 or month > 12:
		return HttpResponseBadRequest('invalid month')

	qs_month = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(origin__year=year, origin__month=month)
	first = qs_month.order_by('-origin', '-pk').first()
	if not first:
		return JsonResponse({
			'items': [],
			'next_cursor': None,
			'has_more': False,
		})

	newer_qs = qs_month.filter(
		Q(origin__gt=first.origin) | Q(origin=first.origin, pk__gt=first.pk)
	).order_by('origin', 'pk')[:3]
	older_qs = qs_month.filter(
		Q(origin__lt=first.origin) | Q(origin=first.origin, pk__lt=first.pk)
	).order_by('-origin', '-pk')[:3]

	blogs = list(newer_qs) + [first] + list(older_qs)
	blogs.sort(key=lambda b: (b.origin, b.pk), reverse=True)

	items = []
	for blog in blogs:
		comments = Comment.objects.filter(page=blog.pk).order_by('-pk')
		html = render_to_string(
			'blog_show_post.html',
			{'blog_active': blog, 'comments': comments},
			request=request,
		)
		items.append({'html': html})

	next_cursor = None
	has_more = False
	last = blogs[-1]
	has_more = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(
		Q(origin__lt=last.origin) | Q(origin=last.origin, pk__lt=last.pk)
	).exists()
	if has_more:
		next_cursor = {
			'before_origin': last.origin.isoformat(),
			'before_pk': last.pk,
		}

	return JsonResponse({
		'items': items,
		'next_cursor': next_cursor,
		'has_more': has_more,
	})


def home_articles_index(request):
	resp = _home_articles_redirect_if_direct_nav(request)
	if resp:
		return resp

	allowed_ids = list(home_categories_queryset().values_list('pk', flat=True))
	selected_category_ids = _home_parse_selected_category_ids(request, allowed_ids)
	search_q = _home_search_q(request)

	qs = home_featured_blogs_queryset(selected_category_ids, search_q=search_q).values('pk', 'origin')
	items = []
	for row in qs:
		o = row['origin']
		items.append({
			'pk': row['pk'],
			'origin': o.isoformat(),
			'year': o.year,
		})
	return JsonResponse({'items': items})


def home_articles_html(request):
	resp = _home_articles_redirect_if_direct_nav(request)
	if resp:
		return resp

	allowed_ids = list(home_categories_queryset().values_list('pk', flat=True))
	selected_category_ids = _home_parse_selected_category_ids(request, allowed_ids)
	search_q = _home_search_q(request)

	pks_s = request.GET.get('pks', '')
	if not pks_s:
		return HttpResponseBadRequest('missing pks')
	try:
		pks = [int(x) for x in pks_s.split(',') if x.strip()]
	except ValueError:
		return HttpResponseBadRequest('invalid pks')
	if not pks:
		return HttpResponseBadRequest('invalid pks')
	# Limit to keep response reasonable
	pks = pks[:25]

	blogs = list(home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(pk__in=pks))
	by_pk = {b.pk: b for b in blogs}

	items = []
	for pk in pks:
		blog = by_pk.get(pk)
		if not blog:
			continue
		comments = Comment.objects.filter(page=blog.pk).order_by('-pk')
		html = render_to_string(
			'blog_show_post.html',
			{'blog_active': blog, 'comments': comments},
			request=request,
		)
		items.append({'pk': pk, 'html': html})

	return JsonResponse({'items': items})


def index(request):
	all_categories = home_categories_queryset()
	allowed_ids = list(all_categories.values_list('pk', flat=True))
	selected_category_ids = _home_parse_selected_category_ids(request, allowed_ids)
	search_q = _home_search_q(request)

	blogs = list(home_featured_blogs_queryset(selected_category_ids, search_q=search_q)[:HOME_FEATURED_PAGE_SIZE])
	blogs_display = _home_blogs_display_entries(blogs)

	home_years = [d.year for d in home_featured_blogs_queryset(selected_category_ids, search_q=search_q).dates('origin', 'year', order='DESC')]
	months_by_year = {}
	for d in home_featured_blogs_queryset(selected_category_ids, search_q=search_q).dates('origin', 'month', order='DESC'):
		months_by_year.setdefault(d.year, set()).add(d.month)
	months_by_year_json = json.dumps({str(y): sorted(list(ms)) for (y, ms) in months_by_year.items()})

	home_articles_next_cursor = None
	if blogs:
		last = blogs[-1]
		if home_featured_blogs_queryset(selected_category_ids, search_q=search_q).filter(
			Q(origin__lt=last.origin) | Q(origin=last.origin, pk__lt=last.pk)
		).exists():
			home_articles_next_cursor = {
				'before_origin': last.origin.isoformat(),
				'before_pk': last.pk,
			}

	movies = DBobjects.objects.filter(category__name='movies').order_by('-pk')[:10]
	tvseries = DBobjects.objects.filter(category__name='tvseries').order_by('-flagged', '-pk')[:10]
	audible = DBobjects.objects.filter(category__name='audible').order_by('-pk')[:10]
	paperbooks = DBobjects.objects.filter(category__name='books').order_by('-pk')[:10]
	spotify = DBobjects.objects.filter(category__name='spotify').order_by('name')
	games = DBobjects.objects.filter(category__name='games').order_by('-pk')[:10]
	#profiles = list(UserProfile.objects.all())
	#profiles.sort(key=lambda x: x.birthday_countdown())

	#  Tag cloud, copy from blogs.views
	val_min = 50
	val_max = 120
	freqs = Tag.objects.annotate(frequency=Count('blog__tags'))
	if freqs:
		freq_max = freqs.order_by('-frequency')[0].frequency
		for tag in freqs:
			tag.frequency = (float(tag.frequency) / float(freq_max)) * (val_max - val_min) + val_min
	else:
		freqs = None

	home_articles_stream_config = {
		'moreUrl': reverse('home_articles_more'),
		'newerUrl': reverse('home_articles_newer'),
		'yearUrl': reverse('home_articles_year'),
		'monthUrl': reverse('home_articles_month'),
		'indexUrl': reverse('home_articles_index'),
		'htmlUrl': reverse('home_articles_html'),
		'nextCursor': home_articles_next_cursor,
		'selectedCategoryIds': selected_category_ids,
	}

	return render(request, 'home.html', {
		'category_list': all_categories,
		'home_selected_category_ids': selected_category_ids,
		'query_string': search_q,
		'blogs_display': blogs_display,
		'home_years': home_years,
		'home_months_by_year_json': months_by_year_json,
		'home_articles_stream_config': home_articles_stream_config,
		'movies': movies,
		'audible': audible,
		'paperbooks': paperbooks,
		#'profiles': profiles[:5],
		'spotify': spotify,
		'games': games,
		#'archive_menu': generate_archive_links(False, False, 3),
		'tagfreqs': freqs,  # tag cloud
		'tvseries': tvseries,
	})


def count_query(history_days):
	end_time = datetime.now()
	start_time = end_time - timedelta(days=history_days)
	result = Counter.objects.filter(time__range=(start_time, end_time))
	return result


def search(request):
	"""Site search uses the home page stream; keep /search/?q= as a stable entry point."""
	q = request.GET.urlencode()
	target = reverse('root')
	if q:
		target = '%s?%s' % (target, q)
	return HttpResponseRedirect(target)


def visitor_counts_by_month():
	from django.core.cache import cache
	from django.db.models.functions import Substr

	cached = cache.get(VISITOR_COUNTS_CACHE_KEY)
	if cached is not None:
		return cached

	counter_months = []
	counter_counts = []
	visits = (
		Counter.objects
		.annotate(month=Substr('time', 1, 7))
		.values('month')
		.annotate(count=Count('id'))
		.order_by('month')
	)
	for visit in visits:
		counter_months.append(visit['month'])
		counter_counts.append(visit['count'])

	result = (counter_months, counter_counts)
	cache.set(VISITOR_COUNTS_CACHE_KEY, result, 15 * 60)
	return result


def session_activity_window_label(seconds):
	seconds = int(seconds)
	if seconds >= 3600 and seconds % 3600 == 0:
		hours = seconds // 3600
		if hours == 1:
			return 'siste time'
		return 'siste %s timer' % hours
	if seconds >= 60 and seconds % 60 == 0:
		minutes = seconds // 60
		if minutes == 1:
			return 'siste minutt'
		return 'siste %s minutter' % minutes
	return 'siste %s sekunder' % seconds


@superuser_required
def download_db_backup(request):
	if request.method == 'POST':
		try:
			with site_backup.ops_lock('backup'):
				site_backup.create_latest_snapshot()
		except site_backup.BackupLocked as exc:
			messages.error(request, str(exc))
			return HttpResponseRedirect(reverse('profile'))
		except site_backup.BackupError as exc:
			messages.error(request, 'Kunne ikke lage databasekopi: %s' % exc)
			return HttpResponseRedirect(reverse('profile'))
		return HttpResponseRedirect(reverse('backup_download'))

	path = site_backup.latest_gz_path()
	if not os.path.isfile(path):
		try:
			with site_backup.ops_lock('backup'):
				site_backup.create_latest_snapshot()
		except site_backup.BackupLocked as exc:
			messages.error(request, str(exc))
			return HttpResponseRedirect(reverse('profile'))
		except site_backup.BackupError as exc:
			messages.error(request, 'Kunne ikke lage databasekopi: %s' % exc)
			return HttpResponseRedirect(reverse('profile'))
		path = site_backup.latest_gz_path()

	if not os.path.isfile(path):
		messages.error(request, 'Fant ingen databasekopi å laste ned.')
		return HttpResponseRedirect(reverse('profile'))

	site_backup.mark_last_download()
	add_to_log(request, 'Database dump downloaded')
	stamp = datetime.now().strftime('%Y-%m-%d')
	response = FileResponse(
		open(path, 'rb'),
		as_attachment=True,
		filename='andynor-sqlite-%s.sqlite3.gz' % stamp,
		content_type='application/gzip',
	)
	response['Cache-Control'] = 'no-store'
	return response


@superuser_required
@require_POST
def upload_db_backup(request):
	if request.POST.get('confirm') != 'erstatt':
		messages.error(request, 'Skriv «erstatt» for å bekrefte at den levende databasen skal byttes ut.')
		return HttpResponseRedirect(reverse('profile'))
	uploaded = request.FILES.get('database')
	if uploaded is None:
		messages.error(request, 'Velg en databasefil å laste opp.')
		return HttpResponseRedirect(reverse('profile'))

	fd, incoming = tempfile.mkstemp(prefix='incoming-', suffix='.sqlite3', dir=site_backup.backup_dir())
	os.close(fd)
	try:
		with site_backup.ops_lock('upload'):
			site_backup.materialize_uploaded_sqlite(uploaded, incoming)
			if not site_backup.sqlite_integrity_ok(incoming):
				raise site_backup.BackupError('integrity_check feilet for opplastet database')
			add_to_log(request, 'Database replace started', 1)
			site_backup.install_live_database(incoming)
			incoming = None
			site_backup.mark_last_upload()
			site_backup.restart_gunicorn()
	except site_backup.BackupLocked as exc:
		messages.error(request, str(exc))
		return HttpResponseRedirect(reverse('profile'))
	except site_backup.BackupError as exc:
		messages.error(request, 'Databasebyttet ble avbrutt: %s' % exc)
		return HttpResponseRedirect(reverse('profile'))
	finally:
		if incoming:
			try:
				os.remove(incoming)
			except OSError:
				pass

	# Session lives in the old DB; send the user to login on the new file.
	return HttpResponseRedirect(reverse('user_login') + '?db_restored=1')


@superuser_required
@require_POST
def run_synch(request):
	if request.POST.get('confirm') != 'synch':
		messages.error(request, 'Skriv «synch» for å bekrefte deploy.')
		return HttpResponseRedirect(reverse('profile'))
	try:
		site_backup.start_synch()
	except site_backup.BackupLocked as exc:
		messages.error(request, str(exc))
		return HttpResponseRedirect(reverse('profile'))
	except site_backup.BackupError as exc:
		messages.error(request, str(exc))
		return HttpResponseRedirect(reverse('profile'))
	add_to_log(request, 'Synch started from web', 2)
	messages.success(request, 'Synch er startet. Gunicorn restarter når den er ferdig. Oppdater siden for logg.')
	return HttpResponseRedirect(reverse('profile'))


@permission_required('blog.blog.can_add_blog', raise_exception=True)
def profile(request):
	import operator

	from money.models import Account, SubCategory

	sorted_session_items = sorted(request.session.items(), key=operator.itemgetter(0), reverse=True)
	profiles = list(UserProfile.objects.select_related('user').order_by('surname'))
	account_names = {
		(owner_id, pk): name
		for pk, name, owner_id in Account.objects.filter(
			pk__in=[p.DEFAULT_PAYMENT_ACCOUNT for p in profiles if p.DEFAULT_PAYMENT_ACCOUNT]
		).values_list('pk', 'name', 'owner_id')
	}
	sub_category_names = {
		(owner_id, pk): name
		for pk, name, owner_id in SubCategory.objects.filter(
			pk__in=[p.DEFAULT_EXPENCE_SUB_CATEGORY for p in profiles if p.DEFAULT_EXPENCE_SUB_CATEGORY]
		).values_list('pk', 'name', 'owner_id')
	}
	for user_profile in profiles:
		user_profile.payment_account_label = account_names.get(
			(user_profile.user_id, user_profile.DEFAULT_PAYMENT_ACCOUNT)
		)
		user_profile.expence_sub_category_label = sub_category_names.get(
			(user_profile.user_id, user_profile.DEFAULT_EXPENCE_SUB_CATEGORY)
		)

	blogs = Blog.objects.values('title', 'pk', 'created', 'updated').filter(published=True)
	blogs_new = blogs.order_by('-created')[:10]
	blogs_updated = blogs.order_by('-updated')[:10]

	blogs_draft = Blog.objects.values('title', 'pk', 'created', 'updated').filter(published=False)

	logs = SiteLog.objects.order_by('-pk')[:10]
	latest_comments = (
		Comment.objects
		.select_related('page')
		.only('poster', 'comment', 'created', 'page_id', 'page__id', 'page__title')
		.order_by('-pk')[:7]
	)
	sessions = list(Session.objects.filter(expire_date__gt=datetime.now()))

	counter_months, counter_counts = visitor_counts_by_month()

	session_user_ids = []
	decoded_sessions = []
	for session in sessions:
		uid = session.get_decoded().get('_auth_user_id')
		decoded_sessions.append((session, uid))
		if uid:
			try:
				session_user_ids.append(int(uid))
			except (TypeError, ValueError):
				pass

	users_by_id = User.objects.in_bulk(session_user_ids)
	logged_in = {}
	for session, uid in decoded_sessions:
		if not uid:
			continue
		try:
			user = users_by_id.get(int(uid))
		except (TypeError, ValueError):
			user = None
		if user is None:
			continue
		entry = logged_in.get(user.pk)
		if entry is None:
			entry = {
				'user': user,
				'is_self': False,
				'session_count': 0,
			}
			logged_in[user.pk] = entry
		entry['session_count'] += 1
		if request.session.session_key == session.session_key:
			entry['is_self'] = True

	session_users = list(logged_in.values())
	if request.user.is_authenticated and not any(item['is_self'] for item in session_users):
		session_users.insert(0, {
			'user': request.user,
			'is_self': True,
			'session_count': 1,
		})
	session_users.sort(key=lambda item: (not item['is_self'], str(item['user'])))
	other_users_logged_in = any(not item['is_self'] for item in session_users)
	own_session_count = 0
	for item in session_users:
		if item['is_self']:
			own_session_count = item['session_count']
			break

	dump_overdue, last_dump_at, dump_age_days = site_backup.dump_warning()
	backup_meta = site_backup.read_meta()
	synch_status = site_backup.read_synch_status()
	return render(request, 'profiles.html', {
		'profiles': profiles,
		'session_data': sorted_session_items,
		'blogs_new': blogs_new,
		'blogs_updated': blogs_updated,
		'blogs_draft': blogs_draft,
		'latest_comments': latest_comments,
		'current_time': datetime.now(),
		'session_count': len(sessions),
		'session_interval': session_activity_window_label(settings.SESSION_COOKIE_AGE),
		'session_users': session_users,
		'other_users_logged_in': other_users_logged_in,
		'own_session_count': own_session_count,
		'logs': logs,
		'counter_months': counter_months,
		'counter_counts': counter_counts,
		'show_backup_ops': request.user.is_superuser,
		'dump_overdue': dump_overdue,
		'last_dump_at': last_dump_at,
		'dump_age_days': dump_age_days,
		'last_upload_at': site_backup.parse_iso(backup_meta.get('last_upload')),
		'last_synch_at': site_backup.parse_iso(backup_meta.get('last_synch')),
		'synch_status': synch_status,
		'synch_running': synch_status == 'running',
		'synch_log': site_backup.read_synch_log_tail(),
		'is_production': settings.THIS_ENVIRONMENT == 'DO_PROD',
	})


@permission_required('blog.blog.can_add_blog', raise_exception=True)
def profile_update(request):
	try:
		profile = request.user.profile
	except UserProfile.DoesNotExist:
		messages.error(request, 'Du mangler en brukerprofil. Be administrator om å opprette den.')
		return HttpResponseRedirect(reverse('profile'))

	if request.method == 'POST':
		profile_form = UserProfileForm(request.POST, instance=profile, user=request.user)
		if profile_form.is_valid():
			profile = profile_form.save(commit=False)
			profile.user = request.user
			profile.save()
			messages.success(request, 'Profilen er lagret.')
			return HttpResponseRedirect(reverse('profile'))
	else:
		profile_form = UserProfileForm(instance=profile, user=request.user)

	return render(request, 'profiles_update.html', {
		'form': profile_form,
		'redirect': reverse('profile'),
	})


@permission_required('mysite.user_profile.can_add_user_profile', raise_exception=True)
def profile_delete(request, profile_id):
	entity = UserProfile.objects.get(pk=profile_id)
	entity.delete()
	return HttpResponseRedirect(reverse('profile'))


@login_required
def counter(request, year, month):
	start = datetime(year, month, 1)
	if month == 12:
		end = datetime(year + 1, 1, 1)
	else:
		end = datetime(year, month + 1, 1)
	visitors = Counter.objects.filter(time__gte=start, time__lt=end).order_by('time')

	return render(request, 'counter.html', {
		'visitors': visitors,
		'year': year,
		'month': month,
	})

