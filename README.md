# py27dict

A `dict` for Python 3 that iterates in the same order as a Python 2.7 dict, with fast deep copies that share unchanged parts (copy-on-write).

**Status: early placeholder release (0.0.1).** This version contains no implementation yet. The first working release will provide:

- `Py27Dict`: a `dict` subclass whose keys iterate in Python 2.7 order (the CPython 2.7 hash, probe and resize rules for `str`, unicode and integer keys).
- A deep copy that keeps that order and shares sub-trees nobody has changed, so copying a large document and editing one part costs little more than the part edited.
- A native (Rust) implementation with a pure-Python fallback.

It is intended as an optional accelerator for [aws-sam-translator](https://github.com/aws/serverless-application-model), which keeps Python 2.7 key order so that generated logical ids (for example `AWS::ApiGateway::Deployment`) stay stable. See [aws/serverless-application-model#4062](https://github.com/aws/serverless-application-model/issues/4062) for the background and measurements.

## How it differs from py27hash

[py27hash](https://pypi.org/project/py27hash/) reimplements the Python 2.7 hash and iteration order in pure Python. `py27dict` targets the same ordering, adds copy-on-write deep copies, and moves the key-table work into native code.

## License

Apache License 2.0.
