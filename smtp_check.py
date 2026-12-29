"""Run the worker's quota-aware SMTP check from GitHub Actions."""

from mail_worker import main


if __name__ == "__main__":
    raise SystemExit(main(["--smtp-test"]))
