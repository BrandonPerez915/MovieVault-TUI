"""Shared reusable TUI widgets (`tui/shared/widgets/`)."""

from tui.shared.widgets.figlet_header import FigletHeader, render_figlet_markup
from tui.shared.widgets.loading_spinner import LoadingSpinner
from tui.shared.widgets.movie_card import MovieCard
from tui.shared.widgets.movie_grid import MovieGrid
from tui.shared.widgets.person_card import PersonCard, populate_carousel_bar
from tui.shared.widgets.poster import PosterImage
from tui.shared.widgets.state_message import StateMessage
from tui.shared.widgets.user_card import UserCard

__all__ = [
    "FigletHeader",
    "LoadingSpinner",
    "MovieCard",
    "MovieGrid",
    "PersonCard",
    "PosterImage",
    "StateMessage",
    "UserCard",
    "populate_carousel_bar",
    "render_figlet_markup",
]
