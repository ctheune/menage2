{ pkgs, lib, config, inputs, ... }:
# test
{
  packages = [ pkgs.opencode pkgs.prek ];
  languages.python.enable = true;
  languages.python.uv.enable = true;
  # basedpyright resolves imports through the uv environment in
  # .devenv/state/venv (see pyproject.toml), so it must exist before the prek
  # hooks run.
  languages.python.uv.sync.enable = true;

  tasks."menage:upgrade-db" = {
    exec = "uv run alembic -c development.ini upgrade head";
    # Wait for postgres to answer queries, not merely to have started.
    after = [ "devenv:processes:postgres@ready" ];
  };

  processes.menage = {
    after = [ "menage:upgrade-db@succeeded" ];
    exec = "uv run pserve --reload development.ini";
  };

  services.postgres = {
    enable = true;
    initialDatabases = [
      { name = "menage"; }
      { name = "menage-testing"; }
    ];
  };

  services.redis = {
    enable = true;
    port = 6379;
  };

  services.mailpit = {
    enable = true;
  };

  # https://devenv.sh/tests/
  enterTest = ''
    uv run playwright install chromium
    # menage only starts once the migrations ran against a ready postgres, so
    # its port covers the database too. Postgres listens on its unix socket
    # only (listen_addresses is empty), so port 5432 never opens.
    wait_for_port 6543
    uv run pytest -v --tb=short -ra --junitxml=junit.xml |& tee pytest.log
  '';

}
