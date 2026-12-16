from app.agent.fake_provider import DeterministicFakeProvider

app = DeterministicFakeProvider().asgi_app()
