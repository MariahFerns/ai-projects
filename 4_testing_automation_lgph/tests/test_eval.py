"""The evaluation's own checks (eval/metrics.py): no LLM, browser or network."""
from eval.metrics import SITES, code_blocks, count_test_cases, mentions_case_kind, playwright_summary


def test_code_blocks_keeps_test_code_only():
    md = "Here you go:\n```typescript\nimport { test } from '@playwright/test';\ntest('a', async () => {});\n```\n" \
         "```bash\nnpx playwright test\n```"
    blocks = code_blocks(md)
    assert len(blocks) == 1 and "test('a'" in blocks[0]
    assert code_blocks("no code at all") == []


def test_count_test_cases_by_id_or_numbering():
    assert count_test_cases("**TC-01** login\n**TC-02** logout\nTC-02 again") == 2
    assert count_test_cases("### Test Case 1: a\n### Test Case 10: b") == 2
    assert count_test_cases("| 1 | Login works |\n| 2 | Logout works |") == 2
    assert count_test_cases("1. First\n2. Second\n3. Third") == 3
    # numbered headings win over the numbered steps inside each case
    assert count_test_cases("### **1. Negative Test Case: empty form**\n1. Open\n2. Submit\n"
                            "### **2. Edge Test Case: spaces**\n1. Open\n2. Type spaces") == 2


def test_case_kinds():
    assert mentions_case_kind("**Type:** Negative", "negative")
    assert mentions_case_kind("Boundary: 50 characters", "edge")
    assert not mentions_case_kind("Functional only", "edge")


def test_playwright_summary():
    ok = playwright_summary({"stats": {"expected": 7, "unexpected": 2, "flaky": 1, "skipped": 0}, "errors": []})
    assert ok == {"loaded": True, "tests": 10, "passed": 8, "failed": 2, "skipped": 0, "load_errors": []}
    broken = playwright_summary({"stats": {"expected": 0, "unexpected": 0}, "errors": [{"message": "SyntaxError"}]})
    assert not broken["loaded"] and broken["load_errors"] == ["SyntaxError"]


def test_sites_are_https_practice_pages():
    assert len(SITES) == 4 and all(u.startswith("https://") for u in SITES.values())
