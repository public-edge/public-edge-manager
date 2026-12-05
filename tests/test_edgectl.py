"""Operational intent is validated before accessing the owner's API."""
import argparse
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
