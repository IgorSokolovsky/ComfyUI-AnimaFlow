"""What the routes work with: settings, films, characters, pictures, workflows, takes, finished films, the writer and its jobs."""
import json

from .assistant import Assistant
from .errors import AppError
from .film_out import Films
from .jobs import Jobs
from .library import Library
from .pictures import Pictures, Small
from .projects import Projects
from .takes import Takes
from .workflows import Workflows
from .writer import Writer


class Context:
    def __init__(self, data_dir, settings, openrouter):
        self.data_dir = data_dir
        self.settings = settings
        self.openrouter = openrouter
        self.projects = Projects(data_dir)
        self.library = Library(data_dir)
        self.workflows = Workflows(data_dir)
        self.takes = Takes()
        self.films = Films()
        self.pictures = Pictures()
        self.small = Small()
        self.assistant = Assistant(settings, openrouter)
        self.writer = Writer(settings, openrouter, self.assistant)
        self.jobs = Jobs(settings.api_key)
        self.models_cache = None

    def refuse_key(self, body):
        """The key must never reach disk, even if pasted into a story."""
        key = self.settings.api_key()
        text = json.dumps(body, ensure_ascii=False)
        if (key and key in text) or "sk-or-v1-" in text:
            raise AppError("The text contains what looks like an API key. Remove it, then save.")
