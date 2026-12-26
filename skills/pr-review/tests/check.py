"""Run each synthetic suite in isolation. No live repositories or models."""

from pathlib import Path
import os
import subprocess
import sys
import tempfile


def main():
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="review-check-") as tmp:
        config = Path(tmp) / "projects.json"
        config.write_text("{}")
        env = dict(os.environ, PR_REVIEW_RUNS=str(Path(tmp) / "runs"),
                   PR_REVIEW_PROFILES=str(config), PYTHONDONTWRITEBYTECODE="1",
                   NODE_NO_WARNINGS="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run([root / "scripts/pr-review", "verify"], check=True, env=env, cwd=root)
        suites = sorted((root / "tests").glob("test_*.py")) + sorted((root / "tests").glob("test_*.cjs"))
        failed = []
        for test in suites:
            print(test.name, flush=True)
            command = [sys.executable, "-B"] if test.suffix == ".py" else ["node"]
            p = subprocess.run([*command, test], cwd=root, env=env, timeout=180)
            if p.returncode:
                failed.append(test.name)
        if failed:
            sys.exit("FAILED " + ", ".join(failed))
        print(f"OK {len(suites)} suites")


if __name__ == "__main__":
    main()
