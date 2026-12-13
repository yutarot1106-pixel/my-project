import pytest

from meetminutes.cli import main


def test_init_list_and_search_without_ml(tmp_path, monkeypatch, key, capsys):
    monkeypatch.setenv("MEETMINUTES_DB_KEY", key)
    home = tmp_path / "h"
    main(["--home", str(home), "init"])
    assert (home / "meetminutes.db").exists()
    main(["--home", str(home), "list"])
    main(["--home", str(home), "search", "予算"])
    assert "見つかりませんでした" in capsys.readouterr().out


def test_commands_require_init(tmp_path, monkeypatch, key):
    monkeypatch.setenv("MEETMINUTES_DB_KEY", key)
    with pytest.raises(SystemExit):
        main(["--home", str(tmp_path / "none"), "list"])


def test_unknown_config_key_is_rejected(tmp_path, monkeypatch, key):
    monkeypatch.setenv("MEETMINUTES_DB_KEY", key)
    home = tmp_path / "h"
    home.mkdir()
    (home / "config.toml").write_text('whisper_modle = "x"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        main(["--home", str(home), "list"])
