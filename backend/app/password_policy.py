"""Password strength policy for FacelessForge accounts.

Minimum 12 characters plus a bundled common-password blocklist (no external
service). Applied at registration and password reset; existing passwords are
unaffected until their owners change them.
"""

MIN_PASSWORD_LENGTH = 12

_COMMON_PASSWORDS = {
    "password", "password1", "password123", "passw0rd", "p@ssw0rd", "p@ssword",
    "123456", "1234567", "12345678", "123456789", "1234567890", "123123", "111111",
    "000000", "654321", "12345", "1234", "qwerty", "qwerty123", "qwertyuiop",
    "abc123", "abcd1234", "letmein", "welcome", "welcome1", "welcome123",
    "admin", "admin123", "administrator", "root", "login", "user", "guest",
    "monkey", "dragon", "football", "baseball", "soccer", "hockey", "tennis",
    "sunshine", "iloveyou", "princess", "superman", "batman", "spiderman",
    "starwars", "pokemon", "naruto", "lol123", "password1234", "changeme",
    "secret", "secret123", "master", "killer", "hunter", "charlie", "thomas",
    "jordan", "michael", "jennifer", "computer", "internet", "samsung",
    "freedom", "whatever", "trustno1", "shadow", "ashley", "bailey", "pepper",
    "ginger", "nicole", "jessica", "anthony", "justin", "andrew", "joshua",
    "daniel", "matthew", "chocolate", "cheese", "coffee", "summer", "winter",
    "autumn", "spring", "season", "purple", "orange", "banana", "strawberry",
    "qazwsx", "zxcvbnm", "asdfgh", "asdf1234", "1q2w3e", "1q2w3e4r", "1qaz2wsx",
    "q1w2e3r4", "abcd123", "aaaaaa", "abc1234", "test1234", "demo1234",
    "facelessforge", "faceless", "forge123", "ethinx", "ethinx123", "australia",
    "aussie", "adelaide", "sydney", "melbourne", "brisbane", "perth123",
    "cricket", "footy123", "kangaroo", "koala123", "wombat", "vegemite",
    "harley", "yamaha", "suzuki", "kawasaki", "toyota", "holden", "ford1234",
    "mustang", "corvette", "liverpool", "arsenal", "chelsea", "united123",
    "tiger123", "lion1234", "eagle123", "wolf1234", "bear1234", "shark123",
    "matrix", "terminator", "avatar", "titanic", "frozen", "mickey", "minnie",
    "donald", "goofy123", "scooby", "fluffy", "buster", "charlie123",
    "buster123", "maximus", "rocky123", "lucky123", "happy123", "smile123",
    "hello123", "hello1234", "goodbye", "goodluck", "blessed", "family123",
    "friends", "friend123", "love1234", "lovely123", "beautiful", "gorgeous",
    "angel123", "angels", "devil123", "heaven", "hell1234", "god12345",
    "jesus123", "bible123", "church", "prayer", "faith123", "hope1234",
    "money123", "rich1234", "gold1234", "silver", "diamond", "crystal",
    "ruby1234", "pearl123", "amber123", "jade1234", "opals123",
    "zxcv1234", "qwer1234", "asdf12345", "poiuyt", "lkjhgf", "mnbvcx",
    "987654321", "87654321", "7654321", "112233", "121212", "123321",
    "11111111", "00000000", "123456789a", "a123456", "a1234567", "a12345678",
    "aa123456", "abc12345", "abcd12345", "password2024", "password2025",
    "password2026", "summer2024", "summer2025", "winter2024", "winter2025",
}


def _normalised(password: str) -> str:
    """Lowercase and strip trailing digits/symbols for blocklist matching,
    so 'Password123!' still matches 'password'."""
    p = password.lower().strip()
    while p and not p[-1].isalpha():
        p = p[:-1]
    return p


def validate_password_strength(password: str, email: str | None = None) -> str:
    """Return the password if acceptable, else raise ValueError with a
    user-facing message."""
    if password is None or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    lowered = password.lower()
    if lowered in _COMMON_PASSWORDS or _normalised(password) in _COMMON_PASSWORDS:
        raise ValueError("That password is too common. Choose a less predictable one — a short phrase works well.")
    if email:
        local = email.split("@")[0].lower()
        if len(local) >= 4 and local in lowered:
            raise ValueError("Password must not contain your email name.")
    if len(set(password)) < 4:
        raise ValueError("Password is too repetitive. Mix in more variety.")
    return password
