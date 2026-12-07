# Makes the project root importable for tests (graph, agents, report_generator, ...).
# graph.py creates the Gemini client when it's imported, so give it a placeholder key: the tests replace the
# LLM with a fake one and never call Gemini.
import os

os.environ.setdefault("GOOGLE_API_KEY", "test-placeholder")
