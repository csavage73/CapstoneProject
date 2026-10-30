from django.shortcuts import render, redirect
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.contrib.auth import get_user_model
from django import forms
from django.contrib.auth.password_validation import validate_password
from django.views.decorators.http import require_POST
from django.db.models.deletion import ProtectedError
from django.http import JsonResponse

User = get_user_model()


class SignupForm(forms.Form):
    email = forms.EmailField(max_length=255)
    display_name = forms.CharField(max_length=255, required=False)
    password = forms.CharField(strip=False)
    password_confirm = forms.CharField(strip=False)

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data['email'])
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with that email already exists.")
        return email

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get('password')
        confirmation = cleaned.get('password_confirm')
        if password and confirmation and password != confirmation:
            self.add_error('password_confirm', "Passwords don't match.")
        if password:
            user = User(
                email=cleaned.get('email', ''),
                display_name=cleaned.get('display_name', ''),
            )
            try:
                validate_password(password, user)
            except forms.ValidationError as error:
                self.add_error('password', error)
        return cleaned


def home(request):
    if request.user.is_authenticated:
        return redirect('studypath:dashboard')
    return redirect('login')


def signup_view(request):
    if request.method == 'POST':
        form = SignupForm(request.POST)
        if not form.is_valid():
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"{form[field].label}: {error}")
            return render(request, 'core/signup.html')

        user = User.objects.create_user(
            email=form.cleaned_data['email'],
            password=form.cleaned_data['password'],
            display_name=form.cleaned_data['display_name'],
        )
        login(request, user)
        return redirect('studypath:onboarding')

    return render(request, 'core/signup.html')


class LoginForm(forms.Form):
    email = forms.EmailField(max_length=255)
    password = forms.CharField(strip=False)


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ['display_name', 'year_in_school', 'school_name']


@login_required
@require_POST
def edit_profile(request):
    form = ProfileForm(request.POST, instance=request.user)
    if not form.is_valid():
        return JsonResponse({'errors': form.errors}, status=400)
    user = form.save(commit=False)
    user.save(update_fields=['display_name', 'year_in_school', 'school_name', 'updated_at'])
    return JsonResponse({
        'display_name': user.display_name,
        'year_in_school': user.year_in_school,
        'school_name': user.school_name,
        'label': user.display_name or user.email,
    })


def login_view(request):
    if request.method == 'POST':
        form = LoginForm(request.POST)
        user = None
        if form.is_valid():
            email = form.cleaned_data['email']
            # Use the stored spelling for Django's case-sensitive authentication.
            matches = list(User.objects.filter(email__iexact=email).values_list('email', flat=True)[:2])
            if len(matches) < 2:
                user = authenticate(
                    request,
                    username=matches[0] if matches else email,
                    password=form.cleaned_data['password'],
                )

        if user is not None:
            login(request, user)
            return redirect('studypath:dashboard')
        else:
            messages.error(request, "Invalid email or password.")
            return render(request, 'core/login.html')

    return render(request, 'core/login.html')


@login_required
@require_POST
def logout_view(request):
    logout(request)
    return redirect('login')


@login_required
@require_POST
def delete_account(request):
    error = None
    if request.POST.get('confirmation', '').strip() != 'DELETE':
        error = 'Type DELETE to confirm account deletion.'
    elif not request.user.check_password(request.POST.get('password', '')):
        error = 'Your current password is incorrect.'
    if error:
        return render(request, 'studypath/profile.html', {'delete_error': error}, status=400)

    try:
        request.user.delete()
    except ProtectedError:
        return render(request, 'studypath/profile.html', {
            'delete_error': 'Your account could not be deleted because it has protected billing records. Please contact support.',
        }, status=409)
    logout(request)
    messages.success(request, 'Your account has been deleted.')
    return redirect('login')
