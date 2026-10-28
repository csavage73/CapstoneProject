from django.shortcuts import render, redirect
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.contrib.auth import get_user_model

User = get_user_model()


def home(request):
    if request.user.is_authenticated:
        return redirect('studypath:dashboard')
    return redirect('login')


def signup_view(request):
    if request.method == 'POST':
        email = request.POST.get('email')
        display_name = request.POST.get('display_name')
        password = request.POST.get('password')
        password_confirm = request.POST.get('password_confirm')

        if password != password_confirm:
            messages.error(request, "Passwords don't match.")
            return render(request, 'core/signup.html')

        if User.objects.filter(email=email).exists():
            messages.error(request, "An account with that email already exists.")
            return render(request, 'core/signup.html')

        user = User.objects.create_user(
            email=email,
            password=password,
            display_name=display_name,
        )
        login(request, user)
        return redirect('studypath:onboarding')

    return render(request, 'core/signup.html')


def login_view(request):
    if request.method == 'POST':
        email = request.POST.get('email')
        password = request.POST.get('password')

        user = authenticate(request, username=email, password=password)

        if user is not None:
            login(request, user)
            return redirect('studypath:dashboard')
        else:
            messages.error(request, "Invalid email or password.")
            return render(request, 'core/login.html')

    return render(request, 'core/login.html')


@login_required
def logout_view(request):
    logout(request)
    return redirect('home')