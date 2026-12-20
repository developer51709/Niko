from .cafe import SYSTEM_PROMPT_CAFE
from .gandalf import SYSTEM_PROMPT_GANDALF
from .geralt import SYSTEM_PROMPT_GERALT
from .glados import SYSTEM_PROMPT_GLADOS
from .normal import SYSTEM_PROMPT_NORMAL
from .subject_delta import SYSTEM_PROMPT_SUBJECT_DELTA
from .the_dude import SYSTEM_PROMPT_THE_DUDE

#: The order the panels show: defaults first, then movie-inspired, then
#: video-game-inspired personalities. Every key appears in exactly one category.
PERSONALITY_CATEGORIES = {
    "default": ("cafe", "normal"),
    "movies": ("gandalf", "the_dude"),
    "video_games": ("subject_delta", "glados", "geralt"),
}

PERSONALITY_PROMPTS = {
    "cafe": SYSTEM_PROMPT_CAFE,
    "normal": SYSTEM_PROMPT_NORMAL,
    "gandalf": SYSTEM_PROMPT_GANDALF,
    "the_dude": SYSTEM_PROMPT_THE_DUDE,
    "subject_delta": SYSTEM_PROMPT_SUBJECT_DELTA,
    "glados": SYSTEM_PROMPT_GLADOS,
    "geralt": SYSTEM_PROMPT_GERALT,
}
PERSONALITY_KEYS = tuple(PERSONALITY_PROMPTS)
PERSONALITY_CATEGORY_KEYS = tuple(PERSONALITY_CATEGORIES)

__all__ = [
    "PERSONALITY_CATEGORIES",
    "PERSONALITY_CATEGORY_KEYS",
    "PERSONALITY_KEYS",
    "PERSONALITY_PROMPTS",
    "SYSTEM_PROMPT_CAFE",
    "SYSTEM_PROMPT_GANDALF",
    "SYSTEM_PROMPT_GERALT",
    "SYSTEM_PROMPT_GLADOS",
    "SYSTEM_PROMPT_NORMAL",
    "SYSTEM_PROMPT_SUBJECT_DELTA",
    "SYSTEM_PROMPT_THE_DUDE",
]
