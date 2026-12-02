from xml.etree import ElementTree as ET

from pyjabber.features.Features import (
    SASL_feature,
    in_band_registration_feature,
    resource_binding_feature,
    start_tls_feature,
    start_tls_proceed_response,
)
from pyjabber.features.SASL.Mechanism import MECHANISM


def test_in_band_registration_feature():
    element = in_band_registration_feature()
    assert element.tag == "{http://jabber.org/features/iq-register}register"


def test_resource_binding_feature():
    assert resource_binding_feature().tag == "{urn:ietf:params:xml:ns:xmpp-bind}bind"


def test_starttls_required():
    element = start_tls_feature()
    assert element.tag == "{urn:ietf:params:xml:ns:xmpp-tls}starttls"
    assert [child.tag for child in element] == ["required"]


def test_starttls_not_required():
    assert len(start_tls_feature(required=False)) == 0


def test_proceed_response():
    response = ET.fromstring(start_tls_proceed_response())
    assert response.tag == "{urn:ietf:params:xml:ns:xmpp-tls}proceed"


def test_sasl_feature():
    assert [m.text for m in SASL_feature()] == ["PLAIN"]

    element = SASL_feature([MECHANISM.PLAIN, MECHANISM.SCRAM_SHA_1])
    assert element.tag == "{urn:ietf:params:xml:ns:xmpp-sasl}mechanisms"
    assert [m.text for m in element] == ["PLAIN", "SCRAM-SHA-1"]
