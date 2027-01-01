"""HTTP adapters of the accounts API: signup, login, token refresh, logout, the profile and the demo sign-in."""

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.db import transaction
from rest_framework import status
from rest_framework.decorators import (
    api_view, authentication_classes, permission_classes, throttle_classes,
)
from rest_framework.exceptions import NotAuthenticated
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from apps.core.api.errors import NotFound
from apps.core.api.params import object_body
from apps.core.api.throttling import LoginThrottle, PasswordChangeThrottle, RefreshThrottle, SignupThrottle, client_ip

from .. import cookies, services
from ..authentication import Unauthenticated, require_same_site_origin
from .serializers import (
    ChangePasswordSerializer, DemoLoginSerializer, LoginSerializer, ProfileUpdateSerializer,
    SignupSerializer, UserSerializer, profile_payload,
)

# what each demo account shows a visitor, said on the login page
DEMO_HEADLINES = {
    'student': 'A Plus member with courses in progress, grades, a certificate and messages',
    'instructor': 'Teaches published courses: learners, grading, analytics and earnings',
    'admin': 'Moderates new courses and sees every user, the revenue and the reports',
}


def _signed_in(request, user):
    """The answer of a successful sign-in: who signed in, and the session cookies."""
    services.record_login(user, client_ip(request))
    tokens = services.issue_tokens(user)

    body = {
        'user': UserSerializer(user).data,
        'profile': profile_payload(user),
    }
    if cookies.bearer_transport(request):
        body['tokens'] = tokens
    return cookies.set_auth_cookies(Response(body), tokens)


@api_view(['POST'])
@permission_classes([AllowAny])
@authentication_classes([Unauthenticated])
@throttle_classes([SignupThrottle])
def signup(request):
    services.ensure_signup_open()
    serializer = SignupSerializer(data=request.data)
    if serializer.is_valid():
        # the serializer creates the user together with the role profile
        user = serializer.save()

        return Response({
            'user': UserSerializer(user).data,
            'tokens': services.issue_tokens(user),
            'message': 'Registration successful!'
        }, status=status.HTTP_201_CREATED)
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
@permission_classes([AllowAny])
@authentication_classes([Unauthenticated])
@throttle_classes([LoginThrottle])
def login(request):
    """Sign in: the session cookies are set, and the answer says who signed in.

    The token pair is in the body only for callers that use bearer tokens
    (``AUTH_LEGACY_TOKEN_TRANSPORT`` or ``X-Auth-Transport: bearer``): a browser does not need it.
    """
    serializer = LoginSerializer(data=request.data)
    if serializer.is_valid():
        email = serializer.validated_data['email']
        password = serializer.validated_data['password']

        # the authentication backend refuses inactive accounts itself, so one is answered
        # exactly like a wrong password and discloses nothing about the account
        user = authenticate(username=email, password=password)

        if user:
            return _signed_in(request, user)
        return Response({'error': 'Invalid credentials'}, status=status.HTTP_401_UNAUTHORIZED)
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
@permission_classes([AllowAny])
@authentication_classes([Unauthenticated])    # the refresh token is the credential
@throttle_classes([RefreshThrottle])
def refresh(request):
    """Rotate the session: a new access token (and refresh token), set as cookies again.

    The refresh token comes from its cookie; a client that uses bearer tokens (or the front end of
    the release before cookies, once, to migrate) sends it in the body.
    """
    explicit = cookies.explicit_refresh_token(request)
    from_cookie = None if explicit else request.COOKIES.get(settings.AUTH_COOKIE_REFRESH)
    if explicit:
        data = {'refresh': explicit}
    elif from_cookie:
        require_same_site_origin(request)
        data = {'refresh': from_cookie}
    elif cookies.bearer_transport(request):
        data = request.data   # says what is missing
    else:
        raise NotAuthenticated()

    serializer = TokenRefreshSerializer(data=data)
    try:
        serializer.is_valid(raise_exception=True)
    except TokenError as error:
        raise InvalidToken(error.args[0]) from error
    except get_user_model().DoesNotExist as error:
        # a genuine token of an account that is gone: deleted, or the demo was seeded again
        raise InvalidToken('The account of this session no longer exists.') from error
    tokens = serializer.validated_data

    # a browser that authenticated with its cookie never sees the tokens: only a caller that
    # presented the token itself (or asked for bearer transport) gets them back
    asks_for_tokens = request.headers.get('X-Auth-Transport') == 'bearer'
    if asks_for_tokens or (not from_cookie and cookies.bearer_transport(request)):
        response = Response(dict(tokens))
    else:
        response = Response(status=status.HTTP_204_NO_CONTENT)
    return cookies.set_auth_cookies(response, tokens)


@api_view(['POST'])
@permission_classes([AllowAny])
@authentication_classes([Unauthenticated])    # signing out is authenticated by the refresh token
def logout(request):
    """Blacklist the refresh token and clear the session cookies (always, whatever the token says)."""
    raw = cookies.explicit_refresh_token(request)
    if raw is None:
        raw = request.COOKIES.get(settings.AUTH_COOKIE_REFRESH)
        if raw:
            require_same_site_origin(request)   # a page of another site must not sign the user out

    response = Response({'message': 'Logged out successfully'}, status=status.HTTP_205_RESET_CONTENT)
    if raw:
        try:
            RefreshToken(raw).blacklist()
        except TokenError:
            response = Response({'error': 'Invalid or expired refresh token'},
                                status=status.HTTP_400_BAD_REQUEST)
    return cookies.clear_auth_cookies(response)


@api_view(['GET', 'PATCH'])
@permission_classes([IsAuthenticated])
def get_user_profile(request):
    """Who is signed in, with the profile of their role; ``PATCH`` changes what they may change of it."""
    user = request.user
    if request.method == 'PATCH':
        serializer = ProfileUpdateSerializer(data=object_body(request), partial=True, context={'user': user})
        serializer.is_valid(raise_exception=True)
        services.update_profile(user, serializer.validated_data)
        user.refresh_from_db()
    return Response({
        'user': UserSerializer(user).data,
        'profile': profile_payload(user),
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@throttle_classes([PasswordChangeThrottle])
def change_password(request):
    """Change the password: the current one proves it is the owner.

    Every other session of the user ends; this browser gets a fresh pair of session cookies.
    """
    user = request.user
    services.ensure_password_can_change(user)
    serializer = ChangePasswordSerializer(data=object_body(request), context={'user': user})
    serializer.is_valid(raise_exception=True)
    services.change_password(user, serializer.validated_data['new_password'])

    response = Response({'message': 'Your password was changed.'})
    return cookies.set_auth_cookies(response, services.issue_tokens(user))


@api_view(['GET'])
@permission_classes([AllowAny])
@authentication_classes([Unauthenticated])
def demo_accounts(request):
    """Whether the demo sign-in is on, and the accounts the login page offers (none when it is off).

    ``signup_open`` says whether the page may offer a new account.  The students made for one
    visitor (``demo/new-student/``) have an address at ``visitor_domain``.
    """
    return Response({
        'enabled': bool(settings.DEMO_MODE),
        'signup_open': bool(settings.SIGNUP_OPEN),
        'visitor_domain': services.VISITOR_DOMAIN if settings.DEMO_MODE else None,
        'accounts': [
            {
                'role': role,
                'email': user.email,
                'name': f'{user.first_name} {user.last_name}'.strip() or user.email,
                'headline': DEMO_HEADLINES[role],
            }
            for role, user in services.demo_users()
        ],
    })


@api_view(['POST'])
@permission_classes([AllowAny])
@authentication_classes([Unauthenticated])
@throttle_classes([LoginThrottle])
def demo_login(request):
    """Sign in as the demo account of a role, without a password (demo mode only)."""
    if not settings.DEMO_MODE:
        raise NotFound('Demo sign-in is not available.')
    serializer = DemoLoginSerializer(data=object_body(request))
    serializer.is_valid(raise_exception=True)
    with transaction.atomic():      # the account stays locked until its session is written
        return _signed_in(request, services.demo_user(serializer.validated_data['role']))


@api_view(['POST'])
@permission_classes([AllowAny])
@authentication_classes([Unauthenticated])
@throttle_classes([SignupThrottle])
def demo_new_student(request):
    """Sign in as a brand-new student made for this visitor (demo mode only).

    The demo student is a Plus member with a history.  This one starts from nothing, so a visitor
    can enrol in a first course and go through the checkout.
    """
    with transaction.atomic():      # the reset of the demo cannot come between the account and its session
        return _signed_in(request, services.create_visitor())
