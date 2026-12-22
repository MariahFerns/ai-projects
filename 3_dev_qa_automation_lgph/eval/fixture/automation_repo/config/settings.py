"""Test settings. Credentials come from the environment; the defaults are the demo account of the test shop."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class User:
    email: str
    password: str
    name: str


@dataclass(frozen=True)
class Settings:
    demo_user: User


settings = Settings(
    demo_user=User(
        email=os.getenv("DEMO_USER_EMAIL", "asha@example.com"),
        password=os.getenv("DEMO_USER_PASSWORD", "correct-horse-42"),
        name=os.getenv("DEMO_USER_NAME", "Asha"),
    )
)
