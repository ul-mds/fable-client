import base64
import datetime
import os
import random
import uuid
from pathlib import Path
from random import Random

import docker
import httpx2 as httpx
import pytest
from fable_model import (
    MatchConfig,
    SessionCreationRequest,
    SessionDeletionRequest,
    SimilarityAggregator,
    SimilarityMeasure,
)
from mosaic_client import EPIXClient, GPASClient
from mosaic_client.epix import Domain as EPIXDomain
from mosaic_client.epix import IdentifierDomain, Identity, Source
from mosaic_client.gpas import Domain as GPASDomain
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from fable_client import BrokerClient, PPRLClient, ResolverClient
from tests.helpers import next_random_string


@pytest.fixture(scope="session")
def conftest_dir() -> Path:
    return Path(__file__).resolve().parent


@pytest.fixture(scope="session")
def network():
    with Network() as network:
        yield network


@pytest.fixture(scope="session")
def pprl_service_use_testcontainer():
    return not bool(os.environ.get("PYTEST_PPRL_SERVICE_BASE_URL", ""))


@pytest.fixture(scope="session")
def broker_service_use_testcontainer():
    return not bool(os.environ.get("PYTEST_BROKER_SERVICE_BASE_URL", ""))


@pytest.fixture(scope="session")
def epix_use_testcontainer():
    wsdl_url = os.environ.get("PYTEST_EPIX_WSDL_URL", "")
    management_wsdl_url = os.environ.get("PYTEST_EPIX_MANAGEMENT_WSDL_URL", "")

    valid = (wsdl_url == management_wsdl_url == "") or (wsdl_url and management_wsdl_url)

    assert valid, (
        "'PYTEST_EPIX_WSDL_URL' and 'PYTEST_EPIX_MANAGEMENT_WSDL_URL' either both need to be set or none of them."
    )

    return wsdl_url == management_wsdl_url == ""


@pytest.fixture(scope="session")
def gpas_use_testcontainer():
    wsdl_url = os.environ.get("PYTEST_GPAS_WSDL_URL", "")
    domain_wsdl_url = os.environ.get("PYTEST_GPAS_DOMAIN_WSDL_URL", "")

    valid = (wsdl_url == domain_wsdl_url == "") or (wsdl_url and domain_wsdl_url)

    assert valid, "'PYTEST_GPAS_WSDL_URL' and 'PYTEST_GPAS_DOMAIN_WSDL_URL' either both need to be set or none of them."

    return wsdl_url == domain_wsdl_url == ""


@pytest.fixture(scope="session")
def resolver_service_use_testcontainer():
    return not bool(os.environ.get("PYTEST_RESOLVER_SERVICE_BASE_URL", ""))


@pytest.fixture(scope="session")
def pprl_base_url(network, pprl_service_use_testcontainer):
    if not pprl_service_use_testcontainer:
        yield os.environ["PYTEST_PPRL_SERVICE_BASE_URL"]
        return

    pprl_service_tag = os.environ.get("PYTEST_PPRL_SERVICE_VERSION", "latest")
    image = f"ghcr.io/ul-mds/fable-pprl-service:{pprl_service_tag}"

    if pprl_service_tag == "latest":
        docker.from_env().images.pull(image)

    container = (
        DockerContainer(image)
        .with_exposed_ports(8080)
        .waiting_for(LogMessageWaitStrategy("Application startup complete"))
        .with_env("ROLE", "both")
        .with_network(network)
        .with_network_aliases("matcher")
    )

    with container:
        yield f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8080)}"


@pytest.fixture(scope="session")
def neo4j(network, broker_service_use_testcontainer):
    if broker_service_use_testcontainer:
        network_alias = "neo4j"

        container = (
            DockerContainer("neo4j:5.26.27-community")
            .with_env("NEO4J_AUTH", "none")
            .with_network(network)
            .with_network_aliases(network_alias)
            .waiting_for(LogMessageWaitStrategy("Started."))
        )

        with container:
            yield network_alias
    else:
        yield None


@pytest.fixture(scope="session")
def rabbitmq(network, broker_service_use_testcontainer):
    if broker_service_use_testcontainer:
        network_alias = "rabbitmq"

        container = (
            DockerContainer("rabbitmq:3.13.7")
            .with_network(network)
            .with_network_aliases(network_alias)
            .waiting_for(LogMessageWaitStrategy("Server startup complete"))
        )

        with container:
            yield network_alias
    else:
        yield None


@pytest.fixture(scope="session")
def redis(network, broker_service_use_testcontainer):
    if broker_service_use_testcontainer:
        network_alias = "redis"

        container = (
            DockerContainer("redis:8.6.4")
            .with_network(network)
            .with_network_aliases(network_alias)
            .waiting_for(LogMessageWaitStrategy("Ready to accept connections"))
        )

        with container:
            yield network_alias
    else:
        yield None


@pytest.fixture(scope="session")
def broker_worker(
    network,
    broker_service_use_testcontainer,
    pprl_service_use_testcontainer,
    pprl_base_url,
    rabbitmq,
    redis,
    neo4j,
):
    if broker_service_use_testcontainer:
        network_alias = "broker-worker"
        broker_service_tag = os.environ.get("PYTEST_BROKER_SERVICE_VERSION", "latest")
        image = f"ghcr.io/ul-mds/fable-broker:{broker_service_tag}"

        if pprl_service_use_testcontainer:
            pprl_base_url = "http://matcher:8080"

        if broker_service_tag == "latest":
            docker.from_env().images.pull(image)

        container = (
            DockerContainer(image)
            .with_command(["celery", "-A", "fable_broker.worker.celery", "worker", "--loglevel", "INFO"])
            .with_network(network)
            .with_network_aliases(network_alias)
            .waiting_for(LogMessageWaitStrategy("ready"))
            .with_env("AMQP_URL", f"amqp://guest:guest@{rabbitmq}:5672//")
            .with_env("REDIS__URL", f"redis://{redis}:6379/0")
            .with_env("NEO4J_URL", f"bolt://{neo4j}:7687")
            .with_env("PPRL_SERVICE_BASE_URL", pprl_base_url)
        )

        with container:
            yield network_alias
    else:
        yield None


@pytest.fixture(scope="session")
def broker_base_url(
    network,
    broker_service_use_testcontainer,
    pprl_service_use_testcontainer,
    pprl_base_url,
    rabbitmq,
    redis,
    neo4j,
    broker_worker,
):
    if not broker_service_use_testcontainer:
        yield os.environ["PYTEST_BROKER_SERVICE_BASE_URL"]
        return

    broker_service_tag = os.environ.get("PYTEST_BROKER_SERVICE_VERSION", "latest")
    image = f"ghcr.io/ul-mds/fable-broker:{broker_service_tag}"

    if pprl_service_use_testcontainer:
        pprl_base_url = "http://matcher:8080"

    if broker_service_tag == "latest":
        docker.from_env().images.pull(image)

    container = (
        DockerContainer(image)
        .with_command(
            [
                "uvicorn",
                "fable_broker.server:app",
                "--host",
                "0.0.0.0",
                "--port",
                "8080",
                "--workers",
                "1",
                "--log-config",
                "config/logging.yaml",
            ]
        )
        .with_exposed_ports(8080)
        .with_env("AMQP_URL", f"amqp://guest:guest@{rabbitmq}:5672//")
        .with_env("REDIS__URL", f"redis://{redis}:6379/0")
        .with_env("NEO4J_URL", f"bolt://{neo4j}:7687")
        .with_env("PPRL_SERVICE_BASE_URL", pprl_base_url)
        .with_network(network)
        .with_network_aliases("broker-api")
        .waiting_for(LogMessageWaitStrategy("Application startup complete."))
    )

    with container:
        yield f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8080)}"


@pytest.fixture(scope="session")
def postgres(network, gpas_use_testcontainer, conftest_dir):
    if gpas_use_testcontainer:
        network_alias = "postgresql"

        container = (
            DockerContainer("postgres:17.11")
            .with_network(network)
            .with_network_aliases(network_alias)
            .with_env("POSTGRES_PASSWORD", "root")
            .with_env("TZ", "Europe/Berlin")
            .with_name("gpas-postgres")
            .with_command(["-cmax_connections=100", "-cshared_buffers=512MB", "-ceffective_cache_size=5GB"])
            .with_volume_mapping(
                conftest_dir / "docker" / "gpas" / "postgres-sqls",
                "/docker-entrypoint-initdb.d",
                mode="ro",
            )
        )

        with container:
            yield network_alias
    else:
        yield None


@pytest.fixture(scope="session")
def gpas(network, gpas_use_testcontainer, postgres):
    if gpas_use_testcontainer:
        network_alias = "gpas-wildfly"

        container = (
            DockerContainer("mosaicgreifswald/gpas:2026.1.1")
            .waiting_for(LogMessageWaitStrategy("all processes started"))
            .with_exposed_ports(8080)
            .with_network(network)
            .with_network_aliases(network_alias)
            .with_name("gpas-wildfly")
            .with_env("TTP_DB_DBMS", "postgresql")
            .with_env("WF_WAIT_FOR_PORTS", "postgresql:5432:120")
            .with_env(
                "WF_HEALTHCHECK_URLS",
                "\n".join(["http://localhost:8080", "http://localhost:8080/gpas-rest/health/state"]),  # noqa: FLY002
            )
        )

        with container:
            yield container
    else:
        yield None


@pytest.fixture(scope="session")
def gpas_wsdl_url(network, gpas_use_testcontainer, gpas):
    if not gpas_use_testcontainer:
        return os.environ["PYTEST_GPAS_WSDL_URL"]
    else:
        host = gpas.get_container_host_ip()
        port = gpas.get_exposed_port(8080)
        return f"http://{host}:{port}/gpas/gpasService?wsdl"


@pytest.fixture(scope="session")
def gpas_domain_wsdl_url(network, gpas_use_testcontainer, gpas):
    if not gpas_use_testcontainer:
        return os.environ["PYTEST_GPAS_DOMAIN_WSDL_URL"]
    else:
        host = gpas.get_container_host_ip()
        port = gpas.get_exposed_port(8080)
        return f"http://{host}:{port}/gpas/DomainService?wsdl"


@pytest.fixture(scope="session")
def mariadb(network, epix_use_testcontainer, conftest_dir):
    if epix_use_testcontainer:
        network_alias = "mariadb"

        container = (
            DockerContainer("mariadb:11.8")
            .with_network(network)
            .with_network_aliases(network_alias)
            .with_env("MARIADB_ROOT_PASSWORD", "root")
            .with_env("TZ", "Europe/Berlin")
            .with_name("epix-mariadb")
            .with_command(
                ["--max_allowed_packet=20M", "--default-time-zone=Europe/Berlin", "--innodb_buffer_pool_size=2G"]
            )
            .with_volume_mapping(
                conftest_dir / "docker" / "epix" / "mariadb-sqls",
                "/docker-entrypoint-initdb.d",
                mode="ro",
            )
        )

        with container:
            yield network_alias
    else:
        yield None


@pytest.fixture(scope="session")
def epix(network, epix_use_testcontainer, mariadb):
    if epix_use_testcontainer:
        network_alias = "epix-wildfly"

        container = (
            DockerContainer("mosaicgreifswald/epix:2026.1.1")
            .waiting_for(LogMessageWaitStrategy("all processes started"))
            .with_exposed_ports(8080)
            .with_network(network)
            .with_network_aliases(network_alias)
            .with_name("epix-wildfly")
            .with_env("TTP_DB_DBMS", "mariadb")
            .with_env("WF_WAIT_FOR_PORTS", "mariadb:3306:120")
            .with_env(
                "WF_HEALTHCHECK_URLS",
                "\n".join(["http://localhost:8080", "http://localhost:8080/epix-rest/health/state"]),  # noqa: FLY002
            )
        )

        with container:
            yield container
    else:
        yield None


@pytest.fixture(scope="session")
def epix_wsdl_url(network, epix_use_testcontainer, epix):
    if not epix_use_testcontainer:
        return os.environ["PYTEST_EPIX_WSDL_URL"]
    else:
        host = epix.get_container_host_ip()
        port = epix.get_exposed_port(8080)
        return f"http://{host}:{port}/epix/epixService?wsdl"


@pytest.fixture(scope="session")
def epix_management_wsdl_url(network, epix_use_testcontainer, epix):
    if not epix_use_testcontainer:
        return os.environ["PYTEST_EPIX_MANAGEMENT_WSDL_URL"]
    else:
        host = epix.get_container_host_ip()
        port = epix.get_exposed_port(8080)
        return f"http://{host}:{port}/epix/epixManagementService?wsdl"


@pytest.fixture(scope="session")
def resolver_base_url(
    network,
    resolver_service_use_testcontainer,
    pprl_service_use_testcontainer,
    broker_service_use_testcontainer,
    pprl_base_url,
    broker_base_url,
    redis,
    epix,
    gpas,
):
    if not resolver_service_use_testcontainer:
        yield os.environ["PYTEST_RESOLVER_SERVICE_BASE_URL"]
        return

    resolver_service_tag = os.environ.get("PYTEST_RESOLVER_SERVICE_VERSION", "latest")
    image = f"ghcr.io/ul-mds/fable-resolver-mosaic:{resolver_service_tag}"

    if pprl_service_use_testcontainer:
        pprl_base_url = "http://matcher:8080"

    if broker_service_use_testcontainer:
        broker_base_url = "http://broker-api:8080"

    if resolver_service_tag == "latest":
        docker.from_env().images.pull(image)

    container = (
        DockerContainer(image)
        .with_command(
            [
                "--host",
                "0.0.0.0",
                "--port",
                "8080",
                "--workers",
                "1",
                "--log-config",
                "config/logging.yaml",
            ]
        )
        .with_exposed_ports(8080)
        .with_env("PPRL_SERVICE_BASE_URL", pprl_base_url)
        .with_env("BROKER_SERVICE_BASE_URL", broker_base_url)
        .with_env("REDIS__URL", f"redis://{redis}:6379/0")
        .with_env("DATA_PROVIDER__EPIX_WSDL_URL", "http://epix-wildfly:8080/epix/epixService?wsdl")
        .with_env("DATA_PROVIDER__EPIX_MANAGEMENT_WSDL_URL", "http://epix-wildfly:8080/epix/epixManagementService?wsdl")
        .with_env("DATA_PROVIDER__GPAS_WSDL_URL", "http://gpas-wildfly:8080/gpas/gpasService?wsdl")
        .with_env("DATA_PROVIDER__GPAS_DOMAIN_WSDL_URL", "http://gpas-wildfly:8080/gpas/DomainService?wsdl")
        .with_network(network)
        .with_network_aliases("resolver")
        .waiting_for(LogMessageWaitStrategy("Application startup complete."))
    )

    with container:
        yield f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8080)}"


@pytest.fixture(scope="session")
def pprl_client(pprl_base_url):
    client = httpx.Client(base_url=pprl_base_url)

    assert client.get("healthz").status_code == httpx.codes.OK

    yield PPRLClient(client)

    client.close()


@pytest.fixture(scope="session")
def broker_client(broker_base_url):
    client = httpx.Client(base_url=broker_base_url, timeout=20)

    assert client.get("health").status_code == httpx.codes.OK

    yield BrokerClient(client)

    client.close()


@pytest.fixture(scope="session")
def resolver_client(resolver_base_url):
    client = httpx.Client(base_url=resolver_base_url, timeout=20)

    assert client.get("health").status_code == httpx.codes.OK

    yield ResolverClient(client)

    client.close()


@pytest.fixture(scope="session")
def epix_client(epix_wsdl_url, epix_management_wsdl_url):
    return EPIXClient(epix_wsdl_url, epix_management_wsdl_url)


@pytest.fixture(scope="session")
def gpas_client(gpas_wsdl_url, gpas_domain_wsdl_url):
    return GPASClient(gpas_wsdl_url, gpas_domain_wsdl_url)


@pytest.fixture(scope="session")
def epix_source(epix_client):
    name = next_random_string()
    epix_client.add_source(source=Source(name=name))

    yield name

    epix_client.delete_source(source_name=name)


@pytest.fixture(scope="session")
def epix_identifier_domain(epix_client):
    name = next_random_string()
    epix_client.add_identifier_domain(identifier_domain=IdentifierDomain(name=name, label=name))

    yield name

    epix_client.delete_identifier_domain(identifier_domain_name=name)


@pytest.fixture(scope="session")
def domain_name_factory(epix_client, gpas_client, epix_source, epix_identifier_domain):
    _names = []

    def _factory() -> str:
        name = next_random_string()
        epix_client.add_domain(
            domain=EPIXDomain(
                name=name,
                label=name,
                mpi_domain=epix_client.get_identifier_domain(identifier_domain_name=epix_identifier_domain),
                safe_source=epix_client.get_source(source_name=epix_source),
            ),
        )
        gpas_client.add_domain(domain=GPASDomain(name=name, label=name))

        _names.append(name)

        return name

    yield _factory

    for n in _names:
        epix_client.delete_domain(domain_name=n, force=True)
        gpas_client.delete_domain(domain_name=n)


@pytest.fixture(scope="session")
def domain_name(domain_name_factory):
    return domain_name_factory()


@pytest.fixture(scope="session")
def mpi(epix_client, domain_name, epix_source):
    identity = Identity(
        first_name=next_random_string(),
        last_name=next_random_string(),
        birth_date=datetime.datetime.now(tz=datetime.UTC),
        gender=random.choice(["m", "f"]),
    )
    response = epix_client.request_mpi(domain_name=domain_name, source_name=epix_source, identity=identity)
    return response.person.mpi()


@pytest.fixture(scope="session")
def pseudonym(gpas_client, domain_name, mpi):
    pseudonym = gpas_client.get_or_create_pseudonyms_for(domain_name=domain_name, value=mpi)
    return pseudonym.pseudonym


@pytest.fixture(scope="session")
def rng_factory():
    def _rng():
        return Random(727)

    return _rng


@pytest.fixture()
def rng(rng_factory):
    return rng_factory()


@pytest.fixture(scope="session")
def uuid4_factory():
    def _uuid4():
        return str(uuid.uuid4())

    return _uuid4


@pytest.fixture(scope="session")
def base64_factory(rng_factory):
    rng = rng_factory()

    def _b64():
        return base64.b64encode(rng.randbytes(16)).decode("utf-8")

    return _b64


@pytest.fixture(scope="session", autouse=True)
def faker_session_locale():
    return ["en_US"]


@pytest.fixture(scope="session", autouse=True)
def faker_seed():
    return 727


@pytest.fixture
def session(broker_client):
    session_name = next_random_string()

    r = broker_client.create_session(
        SessionCreationRequest(
            session=session_name,
            match_config=MatchConfig(
                measures=[SimilarityMeasure.cosine, SimilarityMeasure.jaccard],
                thresholds=[0.9],
                aggregator=SimilarityAggregator.avg,
            ),
        ),
    )

    assert r.session.get_secret_value() == session_name

    yield r

    broker_client.delete_session(
        SessionDeletionRequest(
            session=session_name,
            token=r.token,
        ),
    )
