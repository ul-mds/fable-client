import httpx2
import pytest
from fable_model import (
    BaseMaskRequest,
    BaseTransformRequest,
    ClientCreationRequest,
    CLKFilter,
    DoubleHash,
    EmptyValueHandling,
    GlobalTransformerConfig,
    HashAlgorithm,
    HashConfig,
    HashFunction,
    MaskConfig,
    NormalizationTransformer,
    PseudonymsSubmissionRequest,
    ResultsFetchingRequest,
    StaticAttributeConfig,
    TransformConfig,
)

pytestmark = pytest.mark.integration


def _register_client(resolver_client, session, domain_name):
    resolver_client.register_client(
        request=ClientCreationRequest(
            session=session,
            data_source_domain=domain_name,
            transformation=BaseTransformRequest(
                config=TransformConfig(
                    empty_value=EmptyValueHandling.skip,
                ),
                global_transformers=GlobalTransformerConfig(
                    after=[NormalizationTransformer()],
                ),
            ),
            masking=BaseMaskRequest(
                config=MaskConfig(
                    token_size=2,
                    filter=CLKFilter(
                        hash_values=5,
                        filter_size=1_000,
                    ),
                    hash=HashConfig(
                        function=HashFunction(
                            algorithms=[HashAlgorithm.sha1],
                        ),
                        strategy=DoubleHash(),
                    ),
                ),
                attributes=[StaticAttributeConfig(attribute_name="first_name")],
            ),
        )
    )


def test_get_attributes(resolver_client):
    attrs = resolver_client.get_available_attributes()

    assert isinstance(attrs, list)
    assert len(attrs) > 0
    assert all(isinstance(attr, str) for attr in attrs)


def test_get_metadata_attributes(resolver_client):
    attrs = resolver_client.get_available_metadata_attributes()

    assert isinstance(attrs, list)
    assert len(attrs) > 0
    assert all(isinstance(attr, str) for attr in attrs)


def test_register_client(resolver_client, session, domain_name):
    _register_client(resolver_client, session.session, domain_name)


def test_submit(resolver_client, session, domain_name, pseudonym):
    _register_client(resolver_client, session.session, domain_name)

    resolver_client.submit(
        request=PseudonymsSubmissionRequest(
            session=session.session,
            pseudonyms=[pseudonym],
        )
    )


def test_fetch_results(resolver_client, session, domain_name, pseudonym):
    _register_client(resolver_client, session.session, domain_name)

    resolver_client.submit(
        request=PseudonymsSubmissionRequest(
            session=session.session,
            pseudonyms=[pseudonym],
        )
    )

    model = resolver_client.fetch_results(
        request=ResultsFetchingRequest(
            session=session.session,
        )
    )

    assert model.finished
    assert len(model.matches) == 0


def test_version(resolver_base_url, resolver_client):
    assert resolver_client.version == httpx2.get(resolver_base_url).json()["version"]


def test_healthiness(resolver_client):
    assert resolver_client.is_healthy
