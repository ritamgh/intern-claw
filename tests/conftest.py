import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from claw.models import Base


@pytest.fixture
async def db_engine():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db_session(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as session:
        yield session
        await session.rollback()


FIXTURE_JOB_HTML = """
<html><body>
<h1>Software Engineer Intern</h1>
<p>Company: Acme Corp</p>
<p>Location: Bangalore, India</p>
<p>We are looking for a Software Engineer Intern to join our team.
Skills needed: Python, FastAPI, PostgreSQL, Docker.
This is an internship position open to 3rd and 4th year students.
Apply online at our careers page.</p>
</body></html>
"""

FIXTURE_JOB_HTML_2 = """
<html><body>
<h1>ML Research Intern</h1>
<p>Company: DeepMind</p>
<p>Location: Remote</p>
<p>Join our ML team as an intern. Required: PyTorch, Python, LLMs.
Fresh graduates and penultimate year students welcome.
Simple application form — just upload your resume.</p>
</body></html>
"""
