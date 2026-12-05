"""Operational intent is validated before accessing the owner's API."""
import argparse
import datetime
import json
import io
import unittest
import urllib.error
from contextlib import redirect_stdout
from unittest.mock import patch
from public_edge_manager import edgectl


class EdgeCLITest(unittest.TestCase):
    def args(self, **values):
        return argparse.Namespace(command='service-register', domain='App.Example.COM', service='app', service_class='web', probe_path='/health', probe_host='', accepted_statuses='200,401', **values)

    def test_invalid_intent_never_reads_or_writes(self):
        base=vars(self.args())
        cases=[{'domain':'bad/name'}, {'probe_host':'https://example.com'}, {'probe_path':'https://example.com/'}, {'accepted_statuses':'99'}, {'accepted_statuses':'200,no'}, {'service':''}, {'command':'model-set','key':'capacityWeight','value':'"bad"'}, {'command':'model-set','key':'capacityWeight','value':'true'}, {'command':'model-set','key':'latencyDivisorMs','value':'0'}, {'command':'model-set','key':'unreadByAuthority','value':'12'}]
        for values in cases:
            with self.subTest(values=values), patch.object(edgectl,'api') as api:
                with self.assertRaises(ValueError): edgectl.mutate(argparse.Namespace(**(base|values)))
                api.assert_not_called()

    def test_valid_registration_preserves_other_intent_and_fences_write(self):
        obj={'metadata':{'resourceVersion':'41'}}
        runtime={'services':{'old.example.com.':{'service':'old'}},'model':{'capacityWeight':12},'routes':{}}
        with patch.object(edgectl,'load_runtime',return_value=(obj,runtime)), patch.object(edgectl,'api',return_value={}) as api, redirect_stdout(io.StringIO()):
            edgectl.mutate(self.args())
        payload=api.call_args.args[2]
        self.assertEqual(payload['metadata'],{'resourceVersion':'41'})
        self.assertIn('app.example.com.',runtime['services'])
        self.assertIn('old.example.com.',runtime['services'])
        self.assertEqual(runtime['model'],{'capacityWeight':12})

    def test_optional_gateway_crd_absence_keeps_status_available(self):
        missing=urllib.error.HTTPError('https://kubernetes/gateways',404,'Not Found',{},None)
        with patch.object(edgectl,'load_runtime',return_value=({},{})), patch.object(edgectl,'api',side_effect=[{'items':[]},missing]), redirect_stdout(io.StringIO()) as out:
            edgectl.status(None)
        self.assertIn('unavailableResources',out.getvalue())
        self.assertIn('gateway.networking.k8s.io/v1/gateways',out.getvalue())

    def test_permissions_failure_is_not_disguised_as_missing_crd(self):
        denied=urllib.error.HTTPError('https://kubernetes/gateways',403,'Forbidden',{},None)
        with patch.object(edgectl,'load_runtime',return_value=({},{})), patch.object(edgectl,'api',side_effect=[{'items':[]},denied]):
            with self.assertRaises(urllib.error.HTTPError): edgectl.status(None)

    def test_resource_version_conflict_is_not_retried_or_overwritten(self):
        conflict=urllib.error.HTTPError('https://kubernetes/configmap',409,'Conflict',{},None)
        with patch.object(edgectl,'load_runtime',return_value=({'metadata':{'resourceVersion':'41'}},{})), patch.object(edgectl,'api',side_effect=conflict) as api:
            with self.assertRaises(urllib.error.HTTPError): edgectl.mutate(self.args())
        self.assertEqual(api.call_count,1)

class RuntimeLifecycleTest(unittest.TestCase):
    def test_backup_rejects_invalid_types_and_nonfinite_values(self):
        for runtime in ({'services':{'app.example.':{'service':12}},'model':{},'routes':{}}, {'services':{},'model':{'capacityWeight':True},'routes':{}}, {'services':{},'model':{},'routes':{'app':[float('nan')]}}):
            with self.subTest(runtime=runtime), self.assertRaises(ValueError):
                edgectl.validate_document(runtime)

    def test_reset_preview_is_read_only_and_apply_checks_uid_and_version(self):
        obj={'metadata':{'uid':'owner','resourceVersion':'42'}}
        runtime={'services':{},'model':{'capacityWeight':9},'routes':{}}
        args=argparse.Namespace(command='runtime-reset',section='model',apply=False,expected_configmap_uid=None,expected_resource_version=None)
        with patch.object(edgectl,'load_runtime',return_value=(obj,runtime)), patch.object(edgectl,'api') as api, redirect_stdout(io.StringIO()):
            edgectl.runtime_change(args)
            api.assert_not_called()
            args.apply=True
            with self.assertRaises(ValueError): edgectl.runtime_change(args)
            args.expected_configmap_uid='owner';args.expected_resource_version='41'
            with self.assertRaises(ValueError): edgectl.runtime_change(args)
            api.assert_not_called()

    def test_doctor_separates_stale_observation_from_transport(self):
        status={'edges':[{'name':'old','status':{'observedAt':'2000-01-01T00:00:00Z','protocolProbes':{'https':{'reachable':True}}}},{'name':'fresh','status':{'observedAt':datetime.datetime.now(datetime.timezone.utc).isoformat(),'protocolProbes':{'https':{'reachable':False}}}}]}
        with patch.object(edgectl,'status_document',return_value=status), redirect_stdout(io.StringIO()) as out:
            edgectl.doctor(argparse.Namespace(max_age_seconds=90))
        observations=json.loads(out.getvalue())['diagnostics']['observations']
        self.assertEqual([x['observation'] for x in observations],['Stale','Fresh'])
        self.assertFalse(observations[1]['transport']['https']['reachable'])

    def test_restore_corrupt_backup_never_calls_api(self):
        args=argparse.Namespace(command='runtime-restore',file='-',apply=False,expected_resource_version=None)
        with patch.object(edgectl.sys,'stdin',io.StringIO('{broken')), patch.object(edgectl,'api') as api:
            with self.assertRaises(ValueError): edgectl.runtime_change(args)
            api.assert_not_called()

    def test_export_only_runtime_and_identity(self):
        obj={'metadata':{'uid':'owner','resourceVersion':'42'},'data':{'runtime.json':'{}','notRuntime':'excluded'}}
        runtime={'services':{},'model':{},'routes':{}}
        with patch.object(edgectl,'load_runtime',return_value=(obj,runtime)), patch.object(edgectl,'api') as api, redirect_stdout(io.StringIO()) as out:
            edgectl.runtime_export(None)
        api.assert_not_called()
        self.assertEqual(set(json.loads(out.getvalue())),{'schemaVersion','target','runtime'})
        self.assertNotIn('notRuntime',out.getvalue())
