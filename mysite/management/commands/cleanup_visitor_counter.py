from collections import Counter as Tally

from django.core.cache import cache
from django.core.management.base import BaseCommand
from django.db import transaction

from mysite.models import VISITOR_COUNTS_CACHE_KEY, Counter
from mysite.visitor_counter import normalize_visitor_agent, should_skip_visitor_agent


DELETE_BATCH_SIZE = 500


class Command(BaseCommand):
	help = (
		'Remove historical visitor-counter rows that the current User-Agent rules would skip. '
		'Request method and path were not stored, so GET-only counting cannot be applied backwards. '
		'Without --apply this is a dry-run.'
	)

	def add_arguments(self, parser):
		parser.add_argument(
			'--apply',
			action='store_true',
			help='Delete matching rows and truncate overlong User-Agents. Without this flag it is a dry-run.',
		)

	def handle(self, *args, **options):
		apply_changes = bool(options['apply'])
		delete_ids = []
		truncate_ids = []
		skipped_agents = Tally()
		scanned = 0

		for row in Counter.objects.all().only('id', 'agent').iterator():
			scanned += 1
			agent = row.agent or ''
			if should_skip_visitor_agent(agent):
				delete_ids.append(row.id)
				skipped_agents[agent or '(empty)'] += 1
			elif len(agent) > Counter.AGENT_MAX_LENGTH:
				truncate_ids.append(row.id)

		self.stdout.write('Scanned %s counter rows.' % scanned)
		self.stdout.write('Rows matching current skip rules: %s' % len(delete_ids))
		self.stdout.write('Rows with User-Agent longer than %s: %s' % (
			Counter.AGENT_MAX_LENGTH,
			len(truncate_ids),
		))
		if skipped_agents:
			self.stdout.write('Most common skipped User-Agents:')
			for agent, count in skipped_agents.most_common(15):
				self.stdout.write('  %5d  %s' % (count, agent[:120]))

		if not apply_changes:
			self.stdout.write(self.style.WARNING('Dry-run only. Re-run with --apply to write changes.'))
			return

		deleted = 0
		truncated = 0
		with transaction.atomic():
			for start in range(0, len(delete_ids), DELETE_BATCH_SIZE):
				batch = delete_ids[start:start + DELETE_BATCH_SIZE]
				removed, _ = Counter.objects.filter(id__in=batch).delete()
				deleted += removed
			for start in range(0, len(truncate_ids), DELETE_BATCH_SIZE):
				batch_ids = truncate_ids[start:start + DELETE_BATCH_SIZE]
				for row in Counter.objects.filter(id__in=batch_ids).only('id', 'agent'):
					row.agent = normalize_visitor_agent(row.agent)
					row.save(update_fields=['agent'])
					truncated += 1

		cache.delete(VISITOR_COUNTS_CACHE_KEY)
		self.stdout.write(self.style.SUCCESS(
			'Deleted %s rows and truncated %s User-Agents.' % (deleted, truncated)
		))
