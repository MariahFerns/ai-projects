from typing import TypedDict   # define dict of fixed type structure, commonly used to define state between different nodes

class TestState(TypedDict):
    url: str
    website_summary: str
    test_cases: str
    report_path: str
    screenshot_path: str
    playwright_code: str