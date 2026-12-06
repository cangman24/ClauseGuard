"""Explicitly load sample products and orders into the configured database."""

import argparse
import asyncio

from app.config.settings import get_settings
from app.repositories.db import create_engine, create_session_factory, init_schema
from app.services.seed import seed_demo_data


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--travel", action="store_true")
    args = parser.parse_args()
    engine = create_engine(get_settings())
    try:
        await init_schema(engine)
        factory = create_session_factory(engine)
        async with factory.begin() as session:
            if args.travel:
                from app.repositories.models import TravelExpenseRow

                if await session.get(TravelExpenseRow, "EXP10001") is None:
                    session.add(
                        TravelExpenseRow(
                            expense_id="EXP10001",
                            user_id="u_demo",
                            city="上海",
                            nights=2,
                            amount_cents=100000,
                            return_date="2026-12-01",
                            invoice_ready=True,
                            status="draft",
                            version=1,
                        )
                    )
            else:
                await seed_demo_data(session)
    finally:
        await engine.dispose()
    print(
        "Demo data ready for user u_demo: " + ("EXP10001" if args.travel else "ORD10001–ORD10003")
    )


if __name__ == "__main__":
    asyncio.run(main())
