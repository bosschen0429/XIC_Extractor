"""Exercise the shipped sample owner's intention/snapshot Interface."""

from tests.javascript_fixtures import run_asset_case


def _run_metadata_case(case):
    harness = """
import assert from 'node:assert/strict';
const flush = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
const locations = {
  targeted: {raw_dir: '/batch', dll_dir: '/dll', sequence_source: ''},
  untargeted: {raw_dir: '/batch', dll_dir: '/dll', sequence_source: ''},
};
const inputs = page => ({...locations[page]});
function result(role = 'sample', page = 'targeted') {
  return {
    page, input_paths: inputs(page),
    samples: [
      {raw_stem: 'A', sample_role: role, excluded: false},
      {raw_stem: 'B', sample_role: 'qc', excluded: false},
    ],
    overview: {excluded: []},
    summary: {confirmed: true, annotation_source: 'confirmed'},
  };
}
const job = (reply = result(), id = 'read') => ({
  job_id: id, kind: 'samples', page: reply.page, status: 'succeeded', result: reply,
});
async function list(metadata, reply = result()) {
  const completed = job(reply);
  metadata.prepareJob({page: reply.page, ...reply.input_paths})(completed);
  return metadata.completeJob(completed);
}
"""
    run_asset_case("analysis_sample_metadata.js", "createSampleMetadata", harness, case)


def test_completed_listing_is_adopted_without_sharing_mutable_job_rows():
    _run_metadata_case(
        """
const metadata = createSampleMetadata({request: async () => {}, inputs});
const retained = result();
assert.equal(await list(metadata, retained), true);
retained.samples[0].sample_role = 'blank';
retained.overview.excluded.push({raw_stem: 'A', reason: ''});
for (const page of ['targeted', 'untargeted']) {
  assert.deepEqual(metadata.forPage(page).rows.map(row => row.sample_role),
    ['sample', 'qc']);
  assert.deepEqual(metadata.forPage(page).overview.excluded, []);
  assert.throws(() => {
    metadata.forPage(page).rows[0].sample_role = 'blank';
  }, TypeError);
}
"""
    )


def test_a_manual_read_supersedes_validation_before_preview_transport():
    _run_metadata_case(
        """
const validation = deferred();
let requests = 0;
const metadata = createSampleMetadata({
  request: async () => { requests++; return result(); }, inputs,
});
const preview = metadata.preview('targeted', () => validation.promise);
const accept = metadata.prepareJob({page: 'targeted', ...inputs('targeted')});
accept(job());
validation.resolve(true);
assert.equal(await preview, false);
assert.equal(requests, 0);
assert.equal(await metadata.completeJob(job(result('blank'))), true);
assert.equal(metadata.forPage('targeted').rows[0].sample_role, 'blank');
"""
    )


def test_returning_to_a_previous_folder_does_not_revive_its_old_preview():
    _run_metadata_case(
        """
const response = deferred();
const old = result();
const metadata = createSampleMetadata({request: () => response.promise, inputs});
const preview = metadata.preview('targeted');
await flush();
locations.targeted.raw_dir = '/different';
metadata.clear('targeted');
locations.targeted.raw_dir = '/batch';
metadata.clear('targeted');
response.resolve(old);
assert.equal(await preview, false);
assert.deepEqual(metadata.forPage('targeted').rows, []);
"""
    )


def test_shared_edits_invalidate_reads_on_both_flows_without_mutable_rows():
    _run_metadata_case(
        """
const previewResponse = deferred(), saveResponse = deferred();
const writes = [];
const metadata = createSampleMetadata({
  request: (url, values) => {
    if (url.endsWith('/preview')) return previewResponse.promise;
    writes.push(values);
    return saveResponse.promise;
  }, inputs,
});
await list(metadata);
const old = result('sample', 'untargeted');
const preview = metadata.preview('untargeted');
await flush();
const edit = metadata.edit('targeted', {A: {excluded: true}});
await flush();
previewResponse.resolve(old);
assert.equal(await preview, false);
for (const page of ['targeted', 'untargeted']) {
  assert.deepEqual(metadata.forPage(page).rows.map(row => row.excluded),
    [false, false]);
}
assert.deepEqual(writes, [
  {...inputs('targeted'), edits: {A: {excluded: true}}},
]);
assert.equal(metadata.saving, true);
const confirmed = result();
confirmed.samples[0].excluded = true;
confirmed.overview.excluded.push({raw_stem: 'A', reason: ''});
saveResponse.resolve(confirmed);
await edit;
assert.equal(metadata.saving, false);
assert.deepEqual(metadata.forPage('untargeted').overview.excluded,
  [{raw_stem: 'A', reason: ''}]);
"""
    )


def test_confirmed_mirroring_cannot_replace_a_newer_other_flow_intention():
    _run_metadata_case(
        """
const response = deferred();
const metadata = createSampleMetadata({request: () => response.promise, inputs});
const preview = metadata.preview('targeted');
await flush();
const accepted = metadata.prepareJob({
  page: 'untargeted', ...inputs('untargeted'),
});
const completed = job(result('blank', 'untargeted'), 'manual');
accepted(completed);
response.resolve(result());
assert.equal(await preview, true);
assert.deepEqual(metadata.forPage('untargeted').rows, []);
assert.equal(await metadata.completeJob(completed), true);
assert.equal(metadata.forPage('targeted').rows[0].sample_role, 'blank');
assert.equal(metadata.forPage('untargeted').rows[0].sample_role, 'blank');
"""
    )


def test_failed_save_reports_its_error_without_blocking_the_newer_edit():
    _run_metadata_case(
        """
const firstResponse = deferred(), secondResponse = deferred();
const writes = [];
const metadata = createSampleMetadata({
  request: (url, values) => {
    writes.push(values);
    return writes.length === 1 ? firstResponse.promise : secondResponse.promise;
  }, inputs,
});
await list(metadata);
const first = metadata.edit('targeted', {A: {sample_role: 'qc'}});
const failure = assert.rejects(first, /disk full/);
const second = metadata.edit('untargeted', {A: {sample_role: 'blank'}});
await flush();
assert.equal(writes.length, 1);
assert.deepEqual(writes[0].edits.A, {sample_role: 'qc'});
firstResponse.reject(new Error('disk full'));
await failure;
await flush();
assert.equal(writes.length, 2);
assert.deepEqual(writes[1].edits.A, {sample_role: 'blank'});
assert.equal(metadata.saving, true);
secondResponse.resolve(result('blank'));
await second;
assert.equal(metadata.saving, false);
for (const page of ['targeted', 'untargeted']) {
  assert.deepEqual(metadata.forPage(page).rows.map(row => row.sample_role),
    ['blank', 'qc']);
  assert.equal(metadata.forPage(page).source, 'confirmed');
}
"""
    )


def test_a_resumed_listing_from_another_folder_does_not_refresh_this_folder():
    _run_metadata_case(
        """
const old = result();
locations.targeted.raw_dir = '/new-batch';
const metadata = createSampleMetadata({request: assert.fail, inputs});
assert.equal(await metadata.completeJob(job(old), true), false);
assert.deepEqual(metadata.forPage('targeted').rows, []);
"""
    )


def test_canonical_writes_cannot_overlap_an_analysis_job():
    _run_metadata_case(
        """
let busy = true, requests = 0;
const confirmed = result();
confirmed.samples[0].excluded = true;
const metadata = createSampleMetadata({
  inputs, jobBusy: () => busy,
  request: async () => { requests++; return confirmed; },
});
await list(metadata);
assert.equal(metadata.canEdit, false);
await assert.rejects(metadata.edit('targeted', {A: {excluded: true}}),
  /目前工作/);
assert.equal(requests, 0);
assert.equal(metadata.forPage('targeted').rows[0].excluded, false);
busy = false;
assert.equal(metadata.canEdit, true);
await metadata.edit('targeted', {A: {excluded: true}});
assert.equal(requests, 1);
assert.equal(metadata.forPage('targeted').rows[0].excluded, true);
"""
    )


def test_choosing_the_same_folder_during_its_read_lists_files_added_since():
    _run_metadata_case(
        """
const replies = [];
const metadata = createSampleMetadata({
  inputs,
  request: () => {
    replies.push(deferred());
    return replies.at(-1).promise;
  },
});
const first = metadata.readHeaders('targeted');
const again = [metadata.readHeaders('targeted'), metadata.readHeaders('targeted')];
assert.equal(replies.length, 1);
replies[0].resolve(result());
await flush();
assert.equal(replies.length, 2);
const later = result();
later.samples.push({raw_stem: 'C', sample_role: 'sample', excluded: false});
replies[1].resolve(later);
assert.deepEqual(await Promise.all([first, ...again]), [true, true, true]);
assert.equal(replies.length, 2);
for (const page of ['targeted', 'untargeted'])
  assert.deepEqual(metadata.forPage(page).rows.map(row => row.raw_stem),
    ['A', 'B', 'C']);
"""
    )


def test_a_header_read_from_before_a_folder_change_cannot_drop_the_new_file():
    _run_metadata_case(
        """
const headers = [];
let folder = result();
const metadata = createSampleMetadata({
  inputs,
  request: async (path) => {
    if (path === '/api/samples/preview') return folder;
    headers.push(deferred());
    return headers.at(-1).promise;
  },
});
await metadata.preview('targeted');
const reading = metadata.readHeaders('targeted');
const before = result();
folder = result();
folder.samples.push({raw_stem: 'C', sample_role: 'sample', excluded: false});
assert.equal(await metadata.refreshFolder('targeted'), true);
headers[0].resolve(before);
await flush();
const stems = () => metadata.forPage('targeted').rows.map(row => row.raw_stem);
assert.deepEqual(stems(), ['A', 'B', 'C']);
assert.equal(headers.length, 2);
headers[1].resolve(folder);
assert.equal(await reading, true);
assert.deepEqual(stems(), ['A', 'B', 'C']);
"""
    )
