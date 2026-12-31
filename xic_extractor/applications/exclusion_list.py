"""Generate and publish a DDA exclusion list run from one recipe."""

from pathlib import Path

from xic_extractor.exclusion_list.build import (
    BlankBackground,
    BuildResult,
    read_background,
    select_lists,
)
from xic_extractor.exclusion_list.export import write_exclusion_lists
from xic_extractor.exclusion_list.recipe import Recipe, read_recipe


def generate_exclusion_lists(
    recipe_path: Path,
    dll_dir: Path,
    *,
    output_dir: Path | None = None,
    blank: Path | None = None,
) -> tuple[BuildResult, Path]:
    recipe = read_recipe(recipe_path, output_dir, blank=blank)
    return publish_exclusion_lists(recipe, dll_dir)


def publish_exclusion_lists(
    recipe: Recipe, dll_dir: Path, *, background: BlankBackground | None = None
) -> tuple[BuildResult, Path]:
    result = select_lists(recipe, background or read_background(recipe, dll_dir))
    return result, write_exclusion_lists(result, recipe)
