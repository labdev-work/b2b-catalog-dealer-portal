import json
import threading
import unittest
import urllib.request
from server import PortalStore, make_server


class TestB2BPortal(unittest.TestCase):
    def setUp(self):
        self.store = PortalStore(':memory:')
        self.srv = make_server(self.store, port=0)
        self.port = self.srv.server_address[1]
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_guest_hides_stock_and_dealer_sees_wholesale_and_csv_import(self):
        base = f'http://127.0.0.1:{self.port}'
        guest = json.loads(urllib.request.urlopen(f'{base}/api/products').read())
        self.assertFalse(guest['dealer'])
        self.assertEqual(len(guest['items']), 3)
        self.assertNotIn('stock', guest['items'][0])

        req = urllib.request.Request(f'{base}/api/login', data=json.dumps({'login': 'dealer', 'password': 'dealer123'}).encode(), method='POST')
        auth = json.loads(urllib.request.urlopen(req).read())
        tok = auth['token']

        csv_body = 'sku,stock,dealer_price\nKM-80-50,99,55000\n'.encode('utf-8')
        imp_req = urllib.request.Request(f'{base}/api/dealer/import-csv', data=csv_body, headers={'Authorization': f'Bearer {tok}'}, method='POST')
        imp = json.loads(urllib.request.urlopen(imp_req).read())
        self.assertEqual(imp['updated'], 1)

        d_req = urllib.request.Request(f'{base}/api/products?q=KM-80', headers={'Authorization': f'Bearer {tok}'})
        dealer_data = json.loads(urllib.request.urlopen(d_req).read())
        self.assertTrue(dealer_data['dealer'])
        self.assertEqual(dealer_data['items'][0]['stock'], 99)
        self.assertEqual(dealer_data['items'][0]['dealer_price'], 55000)


if __name__ == '__main__':
    unittest.main()
