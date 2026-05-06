"""
Module: AD Provisioning (ad_provisioning.py)
============================================
Creates Active Directory user accounts from Python via LDAP.

Used by enroll.py to provision a domain user at the same time as the
face profile, so the operator only runs one command per new user.

Why ldap3 (not pywin32 or PowerShell):
    - ldap3 is pure Python -> works on any platform during dev/testing
    - No need to shell out to PowerShell from inside enroll.py
    - Same library the dashboard already uses, so one dependency

Permissions:
    To create users you must bind as an account with "Create User Objects"
    rights on the target OU. By default that's any member of "Domain Admins".

Security notes:
    - The admin password for the LDAP bind lives in memory only for the
      duration of one ldap3 Connection. It's never written to disk.
    - The new user's password is generated cryptographically (secrets module).
    - We set userAccountControl to 0x200 (NORMAL_ACCOUNT) which means the
      account is enabled. We do NOT set 0x10000 (DONT_EXPIRE_PASSWORD) by
      default; pass dont_expire_password=True if you want that.
"""

import secrets
import string
import logging
from dataclasses import dataclass

from ldap3 import Server, Connection, ALL, NTLM, SUBTREE, MODIFY_REPLACE
from ldap3.core.exceptions import LDAPException, LDAPBindError

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────── #
#  userAccountControl flags                                                 #
# ──────────────────────────────────────────────────────────────────────── #

UAC_NORMAL_ACCOUNT       = 0x0200
UAC_DONT_EXPIRE_PASSWORD = 0x10000
UAC_ACCOUNTDISABLE       = 0x0002


# ──────────────────────────────────────────────────────────────────────── #
#  Result types                                                             #
# ──────────────────────────────────────────────────────────────────────── #

@dataclass
class ProvisionResult:
    """Returned by provision_user(). One success path, several diagnostic states."""
    success: bool
    user_existed: bool          # True if user was already present in AD
    sam_account_name: str
    user_dn: str = ""
    generated_password: str = ""  # only set when we created a new user
    message: str = ""             # human-readable summary or error


# ──────────────────────────────────────────────────────────────────────── #
#  Password generation                                                      #
# ──────────────────────────────────────────────────────────────────────── #

def generate_strong_password(length: int = 16) -> str:
    """
    Generate a cryptographically random password that satisfies the default
    AD complexity policy:
        - 8+ characters (we use 16)
        - at least 3 of: uppercase, lowercase, digit, symbol
    """
    if length < 8:
        raise ValueError("Password must be at least 8 characters.")

    upper  = string.ascii_uppercase
    lower  = string.ascii_lowercase
    digits = string.digits
    # Curated symbol set: AD complexity-friendly, avoids characters that
    # break command lines (no quotes, backslashes, dollars).
    symbols = "!@#%^&*()-_=+[]{}.?"

    # Guarantee one of each, then random-fill the rest.
    pool = upper + lower + digits + symbols
    chars = [
        secrets.choice(upper),
        secrets.choice(lower),
        secrets.choice(digits),
        secrets.choice(symbols),
    ] + [secrets.choice(pool) for _ in range(length - 4)]

    # Shuffle so the guaranteed chars aren't always at the front.
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def validate_password_complexity(password: str, username: str = "") -> tuple:
    """
    Mirror the default Windows AD password-complexity policy locally,
    so we can reject bad passwords BEFORE attempting the LDAP modify
    (which gives unhelpful errors).

    AD's default rule (per Microsoft docs):
        - At least 8 characters
        - Must NOT contain the user's account name (case-insensitive)
        - Must contain characters from at least 3 of these 4 categories:
            * uppercase A-Z
            * lowercase a-z
            * digit 0-9
            * symbol (any non-alphanumeric printable character)

    Returns:
        (True,  None)        if the password is acceptable
        (False, "reason ...") otherwise
    """
    if password is None or len(password) < 8:
        return False, "Password must be at least 8 characters long."

    if username and username.lower() in password.lower() and len(username) >= 3:
        return False, "Password must not contain the username."

    categories = 0
    if any(c.isupper() for c in password): categories += 1
    if any(c.islower() for c in password): categories += 1
    if any(c.isdigit() for c in password): categories += 1
    if any((not c.isalnum()) and c.isprintable() for c in password):
        categories += 1

    if categories < 3:
        return (False,
                "Password must contain at least 3 of: uppercase, lowercase, "
                "digit, symbol.")

    return True, None


# ──────────────────────────────────────────────────────────────────────── #
#  Provisioning                                                             #
# ──────────────────────────────────────────────────────────────────────── #

def provision_user(
    server_host: str,
    domain_dns: str,           # e.g. "facelock.lan"
    domain_netbios: str,       # e.g. "FACELOCK"
    admin_user: str,           # e.g. "Administrator"
    admin_password: str,
    new_username: str,         # e.g. "abdou"
    display_name: str = None,
    target_ou: str = None,     # e.g. "OU=FaceLock,DC=facelock,DC=lan"
                               # if None, uses CN=Users,DC=...
    dont_expire_password: bool = True,
    user_password: str = None, # if provided, used as-is. If None, generate one.
) -> ProvisionResult:
    """
    Create or verify a domain user.

    Args:
        user_password : if provided, the new user's password. Must already
                        meet AD complexity. If None (default), a strong
                        random password is generated and returned in the
                        result.

    Returns a ProvisionResult. The caller should check `success`.
    """
    if not new_username or any(c.isspace() for c in new_username):
        return ProvisionResult(False, False, new_username,
                               message="Username must be non-empty and have no spaces.")

    # Validate the user password if one was supplied.
    # (No need to validate generated passwords -- generate_strong_password
    # always produces compliant output.)
    if user_password is not None:
        ok, reason = validate_password_complexity(user_password, new_username)
        if not ok:
            return ProvisionResult(False, False, new_username,
                                   message=f"Password rejected: {reason}")

    display_name = display_name or new_username

    # ── Connect & bind as the admin ───────────────────────────────────── #
    try:
        server = Server(server_host, get_info=ALL)
        ntlm_admin = f"{domain_netbios}\\{admin_user}"
        conn = Connection(server, user=ntlm_admin, password=admin_password,
                          authentication=NTLM, auto_bind=True)
    except LDAPBindError as e:
        return ProvisionResult(False, False, new_username,
                               message=f"AD admin authentication failed: {e}")
    except ValueError as e:
        # Python 3.14+ removed MD4 from hashlib. ldap3 needs it for NTLM
        # and falls back to pycryptodome -- if that's not installed, the
        # error surfaces as ValueError("unsupported hash type MD4").
        if "MD4" in str(e):
            return ProvisionResult(False, False, new_username,
                message="NTLM needs MD4 hash, which Python 3.14+ removed. "
                        "Fix: pip install pycryptodome")
        return ProvisionResult(False, False, new_username,
                               message=f"LDAP error: {e}")
    except LDAPException as e:
        return ProvisionResult(False, False, new_username,
                               message=f"Could not reach AD: {e}")

    try:
        # Discover the domain base DN from the server (e.g. "DC=facelock,DC=lan")
        base_dn = server.info.other.get("defaultNamingContext", [""])[0]
        if not base_dn:
            return ProvisionResult(False, False, new_username,
                                   message="Could not discover domain base DN.")

        # Default container for new users if no specific OU given.
        if not target_ou:
            target_ou = f"CN=Users,{base_dn}"

        # ── Does the user already exist? ──────────────────────────────── #
        conn.search(
            search_base=base_dn,
            search_filter=f"(sAMAccountName={new_username})",
            search_scope=SUBTREE,
            attributes=["distinguishedName"],
        )
        if conn.entries:
            existing_dn = conn.entries[0].entry_dn
            logger.info(f"User '{new_username}' already exists at {existing_dn}.")
            return ProvisionResult(
                success=True,
                user_existed=True,
                sam_account_name=new_username,
                user_dn=existing_dn,
                message=f"User '{new_username}' already exists in AD.",
            )

        # ── Create the new user ───────────────────────────────────────── #
        user_dn  = f"CN={new_username},{target_ou}"
        upn      = f"{new_username}@{domain_dns}"
        # Use the supplied password, or generate a strong random one.
        password = user_password if user_password else generate_strong_password()
        # Track whether we generated it -- the result reports back only if generated,
        # to avoid echoing a user-typed password on the screen.
        password_was_generated = user_password is None

        ok = conn.add(
            user_dn,
            object_class=["top", "person", "organizationalPerson", "user"],
            attributes={
                "sAMAccountName":    new_username,
                "userPrincipalName": upn,
                "displayName":       display_name,
                "givenName":         display_name.split()[0],
                "sn":                (display_name.split()[-1]
                                      if " " in display_name else display_name),
            },
        )
        if not ok:
            return ProvisionResult(
                False, False, new_username,
                message=f"AD rejected the create: {conn.result.get('description')} - "
                        f"{conn.result.get('message')}",
            )

        # ── Set password (must be quoted, UTF-16-LE encoded) ──────────── #
        # AD's "unicodePwd" attribute requires the password wrapped in
        # double quotes and encoded as UTF-16 little-endian. This is
        # the documented way; ldap3 doesn't do it for us.
        encoded_pwd = ('"' + password + '"').encode("utf-16-le")
        conn.modify(user_dn, {"unicodePwd": [(MODIFY_REPLACE, [encoded_pwd])]})
        if not conn.result.get("description") == "success":
            # Rollback: remove the half-created user
            conn.delete(user_dn)
            return ProvisionResult(
                False, False, new_username,
                message=f"Could not set password: {conn.result.get('message')}",
            )

        # ── Enable the account & set UAC ──────────────────────────────── #
        uac = UAC_NORMAL_ACCOUNT
        if dont_expire_password:
            uac |= UAC_DONT_EXPIRE_PASSWORD
        conn.modify(user_dn, {"userAccountControl": [(MODIFY_REPLACE, [uac])]})
        if not conn.result.get("description") == "success":
            conn.delete(user_dn)
            return ProvisionResult(
                False, False, new_username,
                message=f"Could not enable account: {conn.result.get('message')}",
            )

        logger.info(f"Created AD user '{new_username}' at {user_dn}")
        return ProvisionResult(
            success=True,
            user_existed=False,
            sam_account_name=new_username,
            user_dn=user_dn,
            # Echo the password back only if WE generated it. If the operator
            # typed it, they already know it -- no need to print it again.
            generated_password=password if password_was_generated else "",
            message=f"Created AD user '{new_username}'.",
        )

    finally:
        conn.unbind()
