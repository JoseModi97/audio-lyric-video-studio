"""Ensure permanent project deletion stays within the confirmed workspace."""

from pathlib import Path

import pytest

from lyric_studio import project as studio


def make_project(root: Path) -> studio.Project:
    media = root.parent / 'original.wav'
    media.write_bytes(b'source audio')
    return studio.create_project(root, media)


def test_delete_project_removes_project_cache_exports_and_empty_workspace(tmp_path):
    project = make_project(tmp_path / 'song')
    (project.cache_dir / 'waveform.json').write_text('[]', encoding='utf-8')
    (project.exports_dir / 'lyrics.srt').write_text('lyrics', encoding='utf-8')
    outside = tmp_path / 'external-export.wav'
    outside.write_bytes(b'export outside project')

    plan = studio.plan_project_deletion(project.file)
    assert plan.managed_paths == (project.cache_dir, project.exports_dir)
    studio.delete_project(plan)

    assert not project.root.exists()
    assert project.media_path.read_bytes() == b'source audio'
    assert outside.read_bytes() == b'export outside project'


def test_delete_project_preserves_user_files_and_assets_in_managed_directories(tmp_path):
    root = tmp_path / 'mixed workspace'
    root.mkdir()
    original = root / 'original.wav'
    original.write_bytes(b'source')
    notes = root / 'notes.txt'
    notes.write_text('user notes', encoding='utf-8')
    project = studio.create_project(root, original)
    artwork = project.exports_dir / 'original.png'
    artwork.write_bytes(b'original artwork')
    project.style['artwork'] = str(artwork)
    project.save()

    plan = studio.plan_project_deletion(project.file)
    assert plan.managed_paths == (project.cache_dir,)
    assert plan.retained_paths == (project.exports_dir,)
    studio.delete_project(plan)

    assert not project.file.exists()
    assert not project.cache_dir.exists()
    assert original.read_bytes() == b'source'
    assert artwork.read_bytes() == b'original artwork'
    assert notes.read_text(encoding='utf-8') == 'user notes'


def test_delete_project_keeps_data_shared_with_another_manifest(tmp_path):
    project = make_project(tmp_path / 'shared')
    second = project.file.with_name('renamed.json')
    second.write_bytes(project.file.read_bytes())
    export = project.exports_dir / 'lyrics.srt'
    export.write_text('shared export', encoding='utf-8')

    plan = studio.plan_project_deletion(project.file)
    assert plan.managed_paths == ()
    assert plan.retained_paths == (project.cache_dir, project.exports_dir)
    studio.delete_project(plan)

    assert not project.file.exists()
    assert studio.load_project(second).name == project.name
    assert export.read_text(encoding='utf-8') == 'shared export'
    assert (project.root / '.project.lock').is_file()


def test_delete_project_leaves_nested_project_data(tmp_path):
    outer = make_project(tmp_path / 'outer')
    nested = studio.create_project(outer.exports_dir / 'another project', outer.media_path)

    plan = studio.plan_project_deletion(outer.file)
    assert plan.retained_paths == (outer.exports_dir,)
    studio.delete_project(plan)

    assert not outer.file.exists()
    assert nested.file.is_file()


def test_delete_project_does_not_follow_links(tmp_path):
    project = make_project(tmp_path / 'link test')
    outside = tmp_path / 'outside'
    outside.mkdir()
    important = outside / 'important.txt'
    important.write_text('independent file', encoding='utf-8')
    linked = project.exports_dir / 'linked'
    alias = tmp_path / 'project-alias.json'
    try:
        linked.symlink_to(outside, target_is_directory=True)
        alias.symlink_to(project.file)
    except OSError as error:
        pytest.skip(f'This host cannot create symbolic links: {error}')

    with pytest.raises(ValueError, match='original local project file'):
        studio.plan_project_deletion(alias)

    plan = studio.plan_project_deletion(project.file)
    assert plan.retained_paths == (project.exports_dir,)
    studio.delete_project(plan)

    assert linked.is_symlink()
    assert important.read_text(encoding='utf-8') == 'independent file'


def test_stale_plan_and_window_cannot_modify_deleted_project(tmp_path):
    project = make_project(tmp_path / 'updated')
    unrelated = project.root / 'keep.txt'
    unrelated.write_text('keep', encoding='utf-8')
    stale = studio.plan_project_deletion(project.file)
    project.replace_cues([studio.Cue(0, 200, 'changed')])
    project.save()

    with pytest.raises(OSError, match='changed'):
        studio.delete_project(stale)
    assert project.file.is_file()

    plan = studio.plan_project_deletion(project.file)
    studio.delete_project(plan)
    with pytest.raises(OSError, match='changed'):
        project.save()
    assert not project.file.exists()
    assert not project.cache_dir.exists()
    assert not project.exports_dir.exists()
    assert not (project.root / '.project.lock').exists()
    assert unrelated.is_file()


def test_delete_failure_keeps_manifest_available_for_retry(tmp_path, monkeypatch):
    project = make_project(tmp_path / 'retry')
    remove_tree = studio.shutil.rmtree

    def reject_exports(path):
        if path == project.exports_dir:
            raise PermissionError('an export is still open')
        remove_tree(path)

    with monkeypatch.context() as patch:
        patch.setattr(studio.shutil, 'rmtree', reject_exports)
        with pytest.raises(PermissionError, match='still open'):
            studio.delete_project(studio.plan_project_deletion(project.file))

    assert project.file.is_file()
    assert project.exports_dir.is_dir()
    assert not project.cache_dir.exists()
    assert project.media_path.is_file()

    studio.delete_project(studio.plan_project_deletion(project.file))
    assert not project.root.exists()
