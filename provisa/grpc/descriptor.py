# Copyright (c) 2026 Kenneth Stott
# Canary: e68ffb04-4236-48f5-8b90-262250aef2d0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An organisation's gRPC service, compiled: its messages, its methods, its reflection.

An organisation's schema build writes two kinds of proto text. One for the WIRE
(``OrgRuntime.wire_proto``): the union of every role's surface, which requests are decoded and
answers encoded with. And one per ROLE (``proto_files``, a part of each role's surface, meta-roles
included): what that role is served, as its GraphQL schema is — the file a client of that role
downloads. Field numbers are shared, so a role's proto is a subset of the wire's that reads the
same bytes.

Each is compiled here into a descriptor pool of its own — every file is ``provisa.v1``, so no
two fit in one pool — and kept on the organisation's runtime for as long as the text it was
compiled from is the text the runtime holds. A call is decoded and answered with its
organisation's wire descriptor; what a caller is DESCRIBED (server reflection) is its role's.
A model change is served as soon as its build has written the new text."""

# Requirements: REQ-045, REQ-051, REQ-1266

from __future__ import annotations

from typing import Any, Iterable, Iterator

SERVICE_NAME = "provisa.v1.ProvisaService"
_PACKAGE = "provisa.v1"


class OrgDescriptor:
    """One compiled service. Its message classes are its attributes, by message name — the
    names a generated module gives them.

    It keeps the class of every message of its files, nested and imported ones
    (``google.protobuf.Struct``'s) included, and each class keeps the others. protobuf itself holds
    a class only weakly and remakes it when next asked. One let go is a reference cycle, and a
    collection takes it apart while another thread can still be handed it: that thread's message
    then has no descriptor, and reading it ends the process. Held by the classes too, the set
    outlives this service for as long as a request decoded with it does."""

    def __init__(self, proto: str) -> None:
        from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

        from provisa.grpc.schema_gen import compile_descriptor_set

        self.proto = proto
        self.pool = descriptor_pool.DescriptorPool()
        files = descriptor_pb2.FileDescriptorSet.FromString(compile_descriptor_set(proto))
        for file in files.file:  # protoc writes a set in dependency order
            self.pool.Add(file)
        # Every descriptor is held before the first class is made: making a class makes those of
        # its fields, each held by its descriptor.
        described = [
            message
            for file in files.file
            for message in _with_nested(
                self.pool.FindFileByName(file.name).message_types_by_name.values()
            )
        ]
        classes: dict[str, Any] = {
            message.full_name: message_factory.GetMessageClass(message) for message in described
        }
        for message_class in classes.values():
            message_class._provisa_service_classes = classes
        self._classes = classes

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        found = self._classes.get(f"{_PACKAGE}.{name}")
        if found is None:
            raise AttributeError(f"the service has no message {name!r}")
        return found

    def method(self, name: str) -> Any | None:
        """The service's method ``name`` (its descriptor), or None when the service has none."""
        return self.pool.FindServiceByName(SERVICE_NAME).methods_by_name.get(name)

    def request_class(self, method: Any) -> Any:
        return self._classes[method.input_type.full_name]


def _with_nested(messages: Iterable[Any]) -> Iterator[Any]:
    """Each of ``messages`` (descriptors) and every message declared inside it, at any depth."""
    for message in messages:
        yield message
        yield from _with_nested(message.nested_types)


def bound_descriptor(state: Any) -> OrgDescriptor | None:
    """The compiled service of the organisation ``state`` is bound to, or None when its build
    has written none. Compiled when first asked for, and again whenever the organisation's
    proto text is no longer the text it was compiled from."""
    proto = state.wire_proto  # the bound organisation's (AppState.wire_proto)
    if not proto:
        return None
    held = state.grpc_descriptor
    if held is None or held.proto != proto:
        held = state.grpc_descriptor = OrgDescriptor(proto)
    return held


def role_descriptor(state: Any, role_id: str) -> OrgDescriptor | None:
    """The compiled service ``role_id`` is served in the organisation ``state`` is bound to, as the
    bound person is served it -- from the role's own proto, the text its clients download
    (``proto_files``), less any agent the person is not entitled to -- or None for a
    role with none (no data surface, or not a role of this organisation). Compiled when first
    asked for and again when the role's proto has changed: a rebuilt role, a meta-role whose
    members changed."""
    from provisa.api.person_schema import served_proto, withheld_agents

    proto = state.proto_files.get(role_id)
    if not proto:
        return None
    # REQ-2478: as the bound person is served it, kept for each set of agents withheld with the
    # role's proto it was made from.
    key = (role_id, withheld_agents(state, role_id))
    kept = state.grpc_role_descriptors
    held = kept.get(key)
    if held is None or held[0] != proto:
        held = kept[key] = (proto, OrgDescriptor(served_proto(state, role_id, proto)))
    return held[1]
