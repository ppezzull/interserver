"""Fleet spoke mode: an enrolled machine's localhost server is a lane to the hub."""
from bin.server import lane_target


def test_no_endpoint_means_island(tmp_path):
    assert lane_target(["--host", "127.0.0.1"], {}, tmp_path / "hub-endpoint") is None


def test_endpoint_file_turns_localhost_server_into_lane(tmp_path):
    ep = tmp_path / "hub-endpoint"
    ep.write_text("100.70.94.8\n")
    assert lane_target(["--fd", "7", "--host", "127.0.0.1", "--port", "9473"], {}, ep) == (
        "100.70.94.8", 9473, 9473)


def test_hub_bound_to_tailnet_ip_is_never_a_lane(tmp_path):
    ep = tmp_path / "hub-endpoint"
    ep.write_text("100.70.94.8")
    assert lane_target(["--host", "100.70.94.8", "--port", "9473"], {}, ep) is None


def test_env_overrides_endpoint_and_hub_port(tmp_path):
    env = {"INTERSERVER_HUB": "10.0.0.1", "INTERSERVER_PORT": "9500"}
    assert lane_target([], env, tmp_path / "missing") == ("10.0.0.1", 9500, 9473)
