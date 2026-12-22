"""Runs the examples in the docstrings of the modules that need no Home Assistant, as tests."""

import doctest

import allow
import link
import share


def load_tests(loader, tests, ignore):
    for module in (allow, link, share):
        tests.addTests(doctest.DocTestSuite(module))
    return tests
