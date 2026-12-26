"""Mark a local demonstration order paid. This does not process a payment."""
import argparse
import os

from .orders import demo_payment
from .store import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("order_id")
    parser.add_argument("--db", default=os.environ.get("TOMATO_DB", "tomato.sqlite3"))
    args = parser.parse_args()
    demo_payment(Store(args.db), args.order_id)
    print("Demo order marked paid.")


if __name__ == "__main__":
    main()
