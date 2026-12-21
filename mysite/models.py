from django import forms
from django.core.cache import cache
from django.db import models
from django.contrib.auth.models import User
from datetime import date

VISITOR_COUNTS_CACHE_KEY = 'visitor_counts_by_month'


class ApplicationLog(models.Model):
	opprettet = models.DateTimeField(
			verbose_name="Opprettet",
			auto_now_add=True,
			null=True,
			)
	sist_oppdatert = models.DateTimeField(
			verbose_name="Sist oppdatert",
			auto_now=True,
			)
	event_type = models.CharField(
			verbose_name="event_type",
			max_length=30,
			blank=False, null=False,
			help_text=u"event_type",
			)
	message = models.TextField(
			verbose_name="message",
			blank=False, null=False,
			help_text=u"message",
			)
	def __str__(self):
		return u'%s %s %s' % (self.opprettet.strftime('%Y-%m-%d %H:%M:%S'), self.event_type, self.message)

	class Meta:
		verbose_name_plural = "Applikasjonslogger"
		default_permissions = ('add', 'change', 'delete', 'view')


class SiteLog(models.Model):
	ip = models.GenericIPAddressField()
	priority = models.IntegerField(blank=True, null=True)
	time = models.DateTimeField(auto_now_add=True)
	user = models.CharField(max_length=80)
	message = models.CharField(max_length=300)

	class Meta:
		verbose_name = "sidelogg"
		verbose_name_plural = "sidelogger"

	def __str__(self):
		return u'%s: %s' % (self.time, self.message)

	def color(self):
		if self.priority == 1:
			return "log_high"
		if self.priority == 2:
			return "log_medium"
		if self.priority == 3:
			return "log_low"


class Counter(models.Model):
	AGENT_MAX_LENGTH = 300

	ip = models.GenericIPAddressField()
	time = models.DateTimeField(auto_now_add=True, db_index=True)
	agent = models.CharField(max_length=AGENT_MAX_LENGTH)

	class Meta:
		verbose_name = "besøksteller"
		verbose_name_plural = "besøkstellere"
		indexes = [
			models.Index(fields=['ip', 'agent', 'time'], name='counter_ip_agent_time'),
		]

	def __str__(self):
		return u'%s %s' % (self.ip, self.time)

	def save(self, *args, **kwargs):
		super(Counter, self).save(*args, **kwargs)
		cache.delete(VISITOR_COUNTS_CACHE_KEY)

	def delete(self, *args, **kwargs):
		result = super(Counter, self).delete(*args, **kwargs)
		cache.delete(VISITOR_COUNTS_CACHE_KEY)
		return result


class UserProfile(models.Model):
	user = models.OneToOneField(User, related_name="profile", on_delete=models.PROTECT, null=True)
	name = models.CharField(max_length=40, verbose_name='Fornavn')
	surname = models.CharField(max_length=40, blank=True, null=True, verbose_name='Etternavn')
	DEFAULT_PAYMENT_ACCOUNT = models.IntegerField(
		blank=True,
		null=True,
		verbose_name='Standard betalingskonto',
	)
	DEFAULT_EXPENCE_SUB_CATEGORY = models.IntegerField(
		blank=True,
		null=True,
		verbose_name='Standard utgiftskategori',
	)
	DEFAULT_DOWNPAYMENT_COMMENT = models.CharField(
		max_length=40,
		blank=True,
		null=True,
		verbose_name='Standard nedbetalingstekst',
	)
	DEFAULT_SALARY_COMMENT = models.CharField(
		max_length=40,
		blank=True,
		null=True,
		verbose_name='Standard lønnstekst',
	)

	class Meta:
		verbose_name = "brukerprofil"
		verbose_name_plural = "brukerprofiler"

	def __str__(self):
		return u'%s %s' % (self.name, self.surname)

	"""
	def age(this):
		birth = this.date_birth
		if birth is None:
			return ''
		else:
			if this.is_alive:
				today = date.today()
			else:
				today = this.date_death
			try:  # raised when birth date is February 29 and the current year != a leap year
				birthday = birth.replace(year=today.year)
			except ValueError:
				birthday = birth.replace(year=today.year, day=birth.day - 1)

			#return today.year - birth.year
			if birthday > today:
				age = today.year - birth.year - 1
			else:
				age = today.year - birth.year
			return age

	def birthday_countdown(this):
		# return number of days till birthdays
		if not this.is_alive:
			return ''
		else:
			birth = this.date_birth
			if birth is None:
				return ''
			else:
				today = date.today()
				next = compensate_leap_year(birth, today.year)

				if next >= today:  # birthday this year
					return (next - today).days
				else:  # birthday not untill next year
					next = compensate_leap_year(birth, today.year + 1)
					return (next - today).days

def compensate_leap_year(birth, to_year):
	try:
		return birth.replace(year=to_year)
	except:
		return birth.replace(year=to_year, day=birth.day - 1)
	"""


def make_custom_plugins(f):
# http://strattonbrazil.blogspot.com/2011/03/using-jquery-uis-date-picker-on-all.html
	formfield = f.formfield()
	if isinstance(f, models.DateField):
		formfield.widget.format = '%Y-%m-%d'
		formfield.widget.attrs.update({'class': 'datepicker'})

	return formfield


def _owned_payment_accounts(user, current_account_id=None):
	from money.models import Account

	accounts = Account.objects.filter(owner=user)
	if current_account_id:
		accounts = accounts.filter(
			models.Q(account_type__in=('0', '1')) | models.Q(pk=current_account_id)
		)
	else:
		accounts = accounts.exclude(account_type='2')
	return accounts.order_by('name')


def _owned_sub_category_choices(user):
	from money.models import Category, SubCategory

	choices = [('', 'Ikke valgt')]
	categories = Category.objects.filter(owner=user).order_by('name')
	for category in categories:
		options = [
			(str(sub_category.pk), sub_category.name)
			for sub_category in SubCategory.objects.filter(
				owner=user,
				parent_category=category,
			).order_by('name')
		]
		if options:
			choices.append((category.name, options))
	return choices


class UserProfileForm(forms.ModelForm):
	DEFAULT_PAYMENT_ACCOUNT = forms.TypedChoiceField(
		label='Standard betalingskonto',
		required=False,
		coerce=int,
		empty_value=None,
	)
	DEFAULT_EXPENCE_SUB_CATEGORY = forms.TypedChoiceField(
		label='Standard utgiftskategori',
		required=False,
		coerce=int,
		empty_value=None,
	)

	class Meta:
		model = UserProfile
		fields = (
			'name',
			'surname',
			'DEFAULT_PAYMENT_ACCOUNT',
			'DEFAULT_EXPENCE_SUB_CATEGORY',
			'DEFAULT_DOWNPAYMENT_COMMENT',
			'DEFAULT_SALARY_COMMENT',
		)
		formfield_callback = make_custom_plugins

	def __init__(self, *args, **kwargs):
		self.user = kwargs.pop('user', None)
		super(UserProfileForm, self).__init__(*args, **kwargs)
		if self.user is None and getattr(self.instance, 'user_id', None):
			self.user = self.instance.user

		account_choices = [('', 'Ikke valgt')]
		if self.user is not None:
			current_account_id = None
			if self.instance is not None:
				current_account_id = self.instance.DEFAULT_PAYMENT_ACCOUNT
			account_choices.extend(
				(str(account.pk), account.name)
				for account in _owned_payment_accounts(self.user, current_account_id)
			)
			self.fields['DEFAULT_EXPENCE_SUB_CATEGORY'].choices = _owned_sub_category_choices(self.user)
		else:
			self.fields['DEFAULT_EXPENCE_SUB_CATEGORY'].choices = [('', 'Ikke valgt')]
		self.fields['DEFAULT_PAYMENT_ACCOUNT'].choices = account_choices

	def clean_DEFAULT_PAYMENT_ACCOUNT(self):
		account_id = self.cleaned_data.get('DEFAULT_PAYMENT_ACCOUNT')
		if not account_id:
			return None
		from money.models import Account

		if self.user is None or not Account.objects.filter(pk=account_id, owner=self.user).exists():
			raise forms.ValidationError('Velg en betalingskonto som tilhører deg.')
		return account_id

	def clean_DEFAULT_EXPENCE_SUB_CATEGORY(self):
		sub_category_id = self.cleaned_data.get('DEFAULT_EXPENCE_SUB_CATEGORY')
		if not sub_category_id:
			return None
		from money.models import SubCategory

		if self.user is None or not SubCategory.objects.filter(pk=sub_category_id, owner=self.user).exists():
			raise forms.ValidationError('Velg en utgiftskategori som tilhører deg.')
		return sub_category_id


class LoginForm(forms.Form):
	username = forms.CharField(max_length=30)
	password = forms.CharField(widget=forms.PasswordInput)


class ResetPasswordForm(forms.Form):

	def __init__(self, *args, **kwargs):
		self.user = kwargs.pop('user', None)
		super(ResetPasswordForm, self).__init__(*args, **kwargs)

	old_password = forms.CharField(widget=forms.PasswordInput)
	password = forms.CharField(widget=forms.PasswordInput)
	repeat_password = forms.CharField(label='For avoiding typos', widget=forms.PasswordInput)

	def clean_repeat_password(self):
		password = self.cleaned_data['password']
		repeat_password = self.cleaned_data.get('repeat_password', None)
		if password != repeat_password:
			raise forms.ValidationError("You did not enter the same new password!")

		return repeat_password

	def clean_old_password(self):
		old_password = self.cleaned_data['old_password']
		if not self.user.check_password(old_password):
			raise forms.ValidationError("Old password is wrong!")
