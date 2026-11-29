"""
Shared constants and menu label helpers for User HomeScreen
(`tui/screens/user/home/constants.py`).
"""

from typing import Dict, List, Optional, Tuple

from services.user.AuthService import UserSession
from tui.shared.widgets.figlet_header import render_figlet_markup


SEARCH_MODES = [
    ("Movies by title, decade, and language", "mongo_req_1"),
    ("Movies by genre, country, and director", "mongo_req_2"),
    ("Movies by rating, director, and decade", "mongo_req_3"),
    ("Movies by keywords in synopsis", "mongo_req_4"),
    ("Movies by actor and/or director", "mongo_req_6"),
    ("Actor impact analysis and filmography", "mongo_req_7"),
]

DIARY_MODES = [
    ("Recently watched movies", "cassandra_req_1"),
    ("Watched movies filtered by genre", "cassandra_req_2"),
    ("My published reviews", "cassandra_req_3"),
    ("My reviews by rating range", "cassandra_req_4"),
    ("Review history for a movie", "cassandra_req_5"),
    ("Liked reviews", "cassandra_req_6"),
    ("My movie list activity", "cassandra_req_7"),
    ("Followed accounts", "cassandra_req_8"),
]

REC_MODES = [
    ("Users who liked my favorite review", "dgraph_req_1"),
    ("Movies watched by friends in last 7 days", "dgraph_req_2"),
    ("Same-genre movies not in my list", "dgraph_req_3"),
    ("Movies liked by friends (same director)", "dgraph_req_4"),
    ("Movies with actors from films I liked", "dgraph_req_5"),
    ("Potential friends with shared tastes (≥5 in common)", "dgraph_req_6"),
    ("Unwatched movies in my list liked by friends", "dgraph_req_7"),
    ("Movies by recent Actor + Director combo", "dgraph_req_8"),
]

SOCIAL_MODES = [
    ("Search users by username", "social_users"),
    ("Search community reviews (user, movie, keywords)", "social_reviews"),
    ("Recent user & community activity", "social_recent_activity"),
]

SOCIAL_FIELDS: Dict[str, List[Tuple[str, str, str]]] = {
    "social_users": [
        ("username", "Username (optional, leave empty to list all):", "e.g. alex, sofia..."),
    ],
    "social_reviews": [
        ("username", "Author username (optional):", "e.g. sofia_noir"),
        ("movie_title", "Movie title (optional):", "e.g. Inception"),
        ("keywords", "Review keywords (optional):", "e.g. cinematography"),
    ],
    "social_recent_activity": [
        ("username", "Username (optional, leave empty for community feed):", "e.g. marco_scifi"),
    ],
}

_EXPLORE_DEBOUNCE_FIELDS: Dict[str, str] = {
    "title": "movie",
    "movie_title": "movie",
    "favorite_movie_title": "movie",
    "selected_movie_title": "movie",
    "director": "director",
    "director_name": "director",
    "actor": "actor",
    "actor_name": "actor",
    "username": "user",
    "list_name": "list",
}

HOME_ASCII_BANNER = render_figlet_markup(
    "MovieVault",
    font="slant",
    color="#58a6ff",
    subtitle="Your Personal Film Catalog, Reviews & Discovery Vault",
)


def _format_user_menu_label(session: Optional[UserSession]) -> str:
    return f"@{session.username} ▾" if session else "Explorer ▾"

