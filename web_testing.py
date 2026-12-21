"""Настоящий вход в изолированное приложение с одноразовыми тестовыми данными."""

from secrets import token_urlsafe

from auth import create_user


def sign_in(client, folder, role="admin"):
    password = token_urlsafe(24)
    create_user(folder, role, password, role)
    client.headers.update({"X-Metrazh": "1"})
    response = client.post("/login", json={"username": role, "password": password})
    assert response.status_code == 200 and response.json()["role"] == role
