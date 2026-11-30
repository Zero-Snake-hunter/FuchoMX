import os


def test_mongo_client_valida_certificados():
    import database

    kwargs = database.MONGO_CLIENT_KWARGS
    assert "tlsAllowInvalidCertificates" not in kwargs
    assert kwargs["tls"] is True
    assert os.path.isfile(kwargs["tlsCAFile"])
