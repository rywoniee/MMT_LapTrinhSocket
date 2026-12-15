"""Run the existing unittest suite with optional network/terminal separation."""
import argparse
import sys
import unittest
from pathlib import Path


TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_DIR.parent))

INTEGRATION_CLASSES = {
    "test_cli_chat.LoopbackChatTests",
    "test_cli_incoming.ThreeApplicationLoopbackTests",
    "test_cli_transfer.TerminalInputTransferTests",
    "test_cli_transfer.TwoApplicationTransferTests",
    "test_cli_transfer.WebUploadOwnershipTests",
    "test_lifecycle.WorkerShutdownTests",
    "test_lifecycle.WebCompatibilityTests",
    "test_network_regression.AutomaticDiscoveryTests",
    "test_network_regression.LoopbackRegressionTests",
    "test_network_regression.CLIProcessTests",
}


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=("unit", "integration", "all"), default="all", nargs="?")
    args = parser.parse_args()
    discovered = unittest.defaultTestLoader.discover(str(TEST_DIR))
    selected = unittest.TestSuite()
    for test in cases(discovered):
        integration = test.id().rsplit(".", 1)[0] in INTEGRATION_CLASSES
        if args.group == "all" or integration == (args.group == "integration"):
            selected.addTest(test)
    result = unittest.TextTestRunner(verbosity=2).run(selected)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
