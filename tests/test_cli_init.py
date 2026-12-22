"""The front door: what `quick-uvm init` writes and what the README shows must
generate as written.

Up to 1.8.0 `init` wrote `dut.reset_active_low`, a key moved to the top-level
`reset:` block at 1.0.0, so the README's quick start (init, then generate)
failed on its second command, and nothing tested it.
"""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import yaml
from click.testing import CliRunner

from quick_uvm.cli import main as cli
from quick_uvm.models import ProjectConfig

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"


def _generate(cfg: Path, out: Path):
    return CliRunner().invoke(cli, ["generate", "-c", str(cfg), "-o", str(out)])


def test_init_then_generate(tmp_path: Path) -> None:
    cfg = tmp_path / "my_dut.yaml"
    r = CliRunner().invoke(cli, ["init", "--name", "my_dut", "--output", str(cfg)])
    assert r.exit_code == 0, r.output
    data = yaml.safe_load(cfg.read_text())
    assert "reset_active_low" not in data["dut"]
    assert data["reset"] == {"active_low": True}
    assert data["project"]["year"] == datetime.date.today().year
    # the top drives the reset: no agent declares the port
    ports = data["agents"][0]["ports"]
    assert "rst_n" not in [p["name"] for p in ports["inputs"] + ports["outputs"]]

    g = _generate(cfg, tmp_path / "tb")
    assert g.exit_code == 0, g.output
    top = (tmp_path / "tb" / "tb_top.sv").read_text()
    assert "logic rst_n;" in top  # declared and driven by the top
    assert "my_dut_if my_dut_if_inst (.clk(clk), .rst_n(rst_n));" in top


def test_init_dut_name_sets_the_file_names(tmp_path: Path) -> None:
    cfg = tmp_path / "p.yaml"
    r = CliRunner().invoke(cli, ["init", "-n", "proj", "-o", str(cfg), "--dut", "core"])
    assert r.exit_code == 0, r.output
    g = _generate(cfg, tmp_path / "tb")
    assert g.exit_code == 0, g.output
    tb = tmp_path / "tb"
    # the bench's own names follow the DUT; the starter agent's, the project
    assert (tb / "core_env.svh").exists() and (tb / "core_base_test.svh").exists()
    assert not (tb / "proj_env.svh").exists()
    assert (tb / "proj_agt_driver.svh").exists() and (tb / "proj_if.sv").exists()


def _readme_yaml_blocks() -> list[str]:
    return re.findall(r"```yaml\n(.*?)```", README.read_text(encoding="utf-8"), re.S)


def test_readme_yaml_blocks_generate(tmp_path: Path) -> None:
    blocks = _readme_yaml_blocks()
    assert blocks, "the README has no YAML block"
    for i, block in enumerate(blocks):
        cfg = tmp_path / f"readme_{i}.yaml"
        cfg.write_text(block, encoding="utf-8")
        ProjectConfig.from_yaml(str(cfg))  # raises on a refused block
        g = _generate(cfg, tmp_path / f"tb_{i}")
        assert g.exit_code == 0, f"README YAML block {i}:\n{g.output}"


def test_readme_example_links_exist() -> None:
    text = README.read_text(encoding="utf-8")
    links = re.findall(r"\]\((examples/[^)#]+)\)", text)
    assert links
    for link in links:
        assert (ROOT / link).exists(), link
    # the example the README names for the register model has one
    ral = re.search(r"\[`(examples/[^`]+)`\]\([^)]+\) \(RAL\)", text)
    assert ral, "the README names no RAL example"
    yamls = list((ROOT / ral.group(1)).glob("*.yaml"))
    assert any("register_model:" in y.read_text(encoding="utf-8") for y in yamls), (
        ral.group(1)
    )


def test_readme_cli_table_lists_every_command() -> None:
    text = README.read_text(encoding="utf-8")
    listed = set(re.findall(r"^\| `quick-uvm ([a-z-]+)` \|", text, re.M))
    assert listed == set(cli.commands), (listed, set(cli.commands))
