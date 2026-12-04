# Test infrastructure. Nothing under tests/ may be linked into production targets.
include_directories(${CMAKE_SOURCE_DIR}/tests ${CMAKE_SOURCE_DIR}/tests/sim)

# Test-only simulation infrastructure. Never linked into production targets.
add_library(hhsim STATIC sim/mock_radio.c sim/netsim.c)
target_link_libraries(hhsim PUBLIC hhsdr_core)

function(hh_add_test name)
  add_executable(${name} ${ARGN})
  target_link_libraries(${name} PRIVATE hhsdr_core hhsim)
  add_test(NAME ${name} COMMAND ${name})
endfunction()

hh_add_test(test_seq        unit/test_seq.c)
hh_add_test(test_config     unit/test_config.c)
hh_add_test(test_log        unit/test_log.c)
hh_add_test(test_dispatcher unit/test_dispatcher.c)
hh_add_test(test_wire       unit/test_wire.c)
hh_add_test(test_radio      unit/test_radio.c)
hh_add_test(test_discovery  unit/test_discovery.c)
hh_add_test(test_neighbor   unit/test_neighbor.c)
hh_add_test(test_link_health unit/test_link_health.c)
hh_add_test(test_routing    unit/test_routing.c)
hh_add_test(test_forwarder  unit/test_forwarder.c)
hh_add_test(test_recovery   unit/test_recovery.c)
hh_add_test(test_integration integration/test_integration.c)
hh_add_test(test_scenarios  scenario/test_scenarios.c)
hh_add_test(test_topology_scenarios scenario/test_topology_scenarios.c)
hh_add_test(test_route_verification scenario/test_route_verification.c)
hh_add_test(test_status_scenarios scenario/test_status_scenarios.c)
hh_add_test(test_failure_recovery_chain scenario/test_failure_recovery_chain.c)
hh_add_test(test_telemetry_sca unit/test_telemetry_sca.c)
hh_add_test(test_telemetry_verification unit/test_telemetry_verification.c)
hh_add_test(test_node        unit/test_node.c)
hh_add_test(test_status_events unit/test_status_events.c)
hh_add_test(test_interface_compliance unit/test_interface_compliance.c)

# Not hh_add_test: these must link without hhsdr_core, so the linker
# catches any dependency on the legacy stack.
add_library(hhemu STATIC sim/mock_radio.c sim/emu_medium.c)
target_link_libraries(hhemu PUBLIC hhsdr_core_base)

foreach(t test_netif:unit/test_netif.c
          test_netif_emulation:integration/test_netif_emulation.c)
  string(REPLACE ":" ";" parts ${t})
  list(GET parts 0 name)
  list(GET parts 1 src)
  add_executable(${name} ${src})
  target_link_libraries(${name} PRIVATE hhsdr_netif hhemu)
  add_test(NAME ${name} COMMAND ${name})
endforeach()

add_executable(test_mac unit/test_mac.c)
target_link_libraries(test_mac PRIVATE hhsdr_mac)
add_test(NAME test_mac COMMAND test_mac)

add_executable(test_entry unit/test_entry.c)
target_link_libraries(test_entry PRIVATE hhsdr_mac)
add_test(NAME test_entry COMMAND test_entry)

add_executable(test_alloc unit/test_alloc.c)
target_link_libraries(test_alloc PRIVATE hhsdr_mac)
add_test(NAME test_alloc COMMAND test_alloc)

add_executable(test_dscp unit/test_dscp.c)
target_link_libraries(test_dscp PRIVATE hhsdr_mac)
add_test(NAME test_dscp COMMAND test_dscp)

add_executable(test_pdu unit/test_pdu.c)
target_link_libraries(test_pdu PRIVATE hhsdr_mac)
add_test(NAME test_pdu COMMAND test_pdu)

add_executable(test_ring_region unit/test_ring_region.c)
target_link_libraries(test_ring_region PRIVATE hhsdr_ring)
add_test(NAME test_ring_region COMMAND test_ring_region)

add_executable(test_ring_shm unit/test_ring_shm.c)
target_link_libraries(test_ring_shm PRIVATE hhsdr_ring_shm)
add_test(NAME test_ring_shm COMMAND test_ring_shm)

# Fake PL for the ring interface. Test infrastructure, never linked into production.
add_library(hhfakepl STATIC sim/fake_pl.c)
target_link_libraries(hhfakepl PUBLIC hhsdr_ring_pull hhsdr_mac)

add_executable(test_ring_pull unit/test_ring_pull.c)
target_link_libraries(test_ring_pull PRIVATE hhfakepl hhsdr_mac)
add_test(NAME test_ring_pull COMMAND test_ring_pull)

add_executable(test_ring_mac unit/test_ring_mac.c)
target_link_libraries(test_ring_mac PRIVATE hhsdr_ring_mac hhfakepl hhbridgeframes)
add_test(NAME test_ring_mac COMMAND test_ring_mac)

# Ring-based multi-node test network. Test infrastructure, never linked into production.
add_library(hhringnet STATIC sim/ring_net.c)
target_link_libraries(hhringnet PUBLIC hhsdr_ring_mac hhsdr_ring_shm hhfakepl)

add_executable(test_ring_net scenario/test_ring_net.c)
target_link_libraries(test_ring_net PRIVATE hhringnet)
add_test(NAME test_ring_net COMMAND test_ring_net)

# Slot-timed multi-node test network. Test infrastructure, never linked into production.
add_library(hhslotsim STATIC sim/slot_net.c)
target_link_libraries(hhslotsim PUBLIC hhsdr_mac)

add_executable(test_slot_net scenario/test_slot_net.c)
target_link_libraries(test_slot_net PRIVATE hhslotsim)
add_test(NAME test_slot_net COMMAND test_slot_net)

# Call setup refusal on the slot-timed network; needs the data terminal library (libcoap).
if(TARGET hhsdr_dataterm)
  add_executable(test_call_admit_net scenario/test_call_admit_net.c)
  target_link_libraries(test_call_admit_net PRIVATE hhslotsim hhsdr_dataterm)
  add_test(NAME test_call_admit_net COMMAND test_call_admit_net)
endif()

add_executable(test_entry_net scenario/test_entry_net.c)
target_link_libraries(test_entry_net PRIVATE hhslotsim)
target_include_directories(test_entry_net PRIVATE sim)
add_test(NAME test_entry_net COMMAND test_entry_net)

# Entry and leave scenario runner (scripts/entry-scenarios.sh). Not a test.
add_executable(entry_scenarios scenario/entry_scenarios.c)
target_link_libraries(entry_scenarios PRIVATE hhslotsim)
target_include_directories(entry_scenarios PRIVATE sim)

# Frame conversion of hh-slot-bridge, kept apart so it is tested without root.
add_library(hhbridgeframes STATIC ${CMAKE_SOURCE_DIR}/tools/sim/slot_bridge_frames.c)
target_include_directories(hhbridgeframes PUBLIC ${CMAKE_SOURCE_DIR}/tools/sim)
target_link_libraries(hhbridgeframes PUBLIC hhsdr_mac)

add_executable(test_bridge_frames unit/test_bridge_frames.c)
target_link_libraries(test_bridge_frames PRIVATE hhbridgeframes)
add_test(NAME test_bridge_frames COMMAND test_bridge_frames)

# hh-slot-sim: command line runs of the slot-timed network. Development tooling only.
add_executable(hh-slot-sim ${CMAKE_SOURCE_DIR}/tools/sim/hh_slot_sim.c)
target_link_libraries(hh-slot-sim PRIVATE hhslotsim)
set_target_properties(hh-slot-sim PROPERTIES RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR})

# hh-slot-bridge: real-time bridge from Linux TAP interfaces to the slot-timed network.
# Development tooling only. Needs root to run.
add_executable(hh-slot-bridge ${CMAKE_SOURCE_DIR}/tools/sim/hh_slot_bridge.c)
target_link_libraries(hh-slot-bridge PRIVATE hhslotsim hhbridgeframes)
set_target_properties(hh-slot-bridge PROPERTIES RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR})

# hh-ring-bridge: the same bridge with every PDU going through the frame rings and the
# fake PL. Development tooling only. Needs root to run.
add_executable(hh-ring-bridge ${CMAKE_SOURCE_DIR}/tools/sim/hh_ring_bridge.c)
target_include_directories(hh-ring-bridge PRIVATE ${CMAKE_SOURCE_DIR}/tools/sim)
target_link_libraries(hh-ring-bridge PRIVATE hhringnet hhslotsim hhbridgeframes)
set_target_properties(hh-ring-bridge PROPERTIES RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR})

# hh-node: the MAC process of one node, and hh-ring-relay, the PC stand-in for the PL and the
# radio. Development tooling only. hh-node needs CAP_NET_ADMIN to create its TAP.
add_library(hhnoderelay STATIC ${CMAKE_SOURCE_DIR}/tools/node/ring_relay.c)
target_include_directories(hhnoderelay PUBLIC ${CMAKE_SOURCE_DIR}/tools/node)
target_link_libraries(hhnoderelay PUBLIC hhsdr_ring)

add_executable(test_ring_relay unit/test_ring_relay.c)
target_link_libraries(test_ring_relay PRIVATE hhnoderelay)
add_test(NAME test_ring_relay COMMAND test_ring_relay)

add_executable(hh-ring-relay ${CMAKE_SOURCE_DIR}/tools/node/hh_ring_relay.c)
target_link_libraries(hh-ring-relay PRIVATE hhnoderelay hhsdr_ring_shm)
set_target_properties(hh-ring-relay PROPERTIES RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR})

add_library(hhnodestatus STATIC ${CMAKE_SOURCE_DIR}/tools/node/node_status.c)
target_include_directories(hhnodestatus PUBLIC ${CMAKE_SOURCE_DIR}/tools/node)
target_link_libraries(hhnodestatus PUBLIC hhsdr_mac)

add_executable(test_node_status unit/test_node_status.c)
target_link_libraries(test_node_status PRIVATE hhnodestatus)
add_test(NAME test_node_status COMMAND test_node_status)

add_executable(hh-node ${CMAKE_SOURCE_DIR}/tools/node/hh_node.c)
target_link_libraries(hh-node PRIVATE hhsdr_ring_mac hhsdr_ring_shm hhbridgeframes hhnodestatus)
set_target_properties(hh-node PROPERTIES RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR})

add_executable(test_slot unit/test_slot.c)
target_link_libraries(test_slot PRIVATE hhsdr_mac)
add_test(NAME test_slot COMMAND test_slot)

# Protocol codec test. Lives with the codec under protocol/, and links
# hhsdr_protocol rather than reaching into the daemon.
add_executable(test_rc_protocol ${CMAKE_SOURCE_DIR}/protocol/tests/test_rc_protocol.c)
target_link_libraries(test_rc_protocol PRIVATE hhsdr_protocol)
add_test(NAME test_rc_protocol COMMAND test_rc_protocol)

# The shared CLI grammar and the worker-property verbs. Same placement rule:
# it lives with the component it exercises and links only that component.
add_executable(test_rc_cli ${CMAKE_SOURCE_DIR}/protocol/tests/test_rc_cli.c)
target_link_libraries(test_rc_cli PRIVATE hhsdr_protocol)
add_test(NAME test_rc_cli COMMAND test_rc_cli)

# radiod's and radioctl's own tests are registered by their component
# CMakeLists, alongside the code they exercise.

# Tests for the simulation tooling itself. Needs the tools/sim sources, which
# are development tooling and never linked into the production library.
add_executable(test_simui unit/test_simui.c ${CMAKE_SOURCE_DIR}/tools/sim/simui.c)
target_include_directories(test_simui PRIVATE ${CMAKE_SOURCE_DIR}/tools/sim)
target_link_libraries(test_simui PRIVATE hhsdr_core hhsim)
add_test(NAME test_simui COMMAND test_simui)

# Demonstration binary: prints network behavior for a human reader.
# Not registered as a test; it is a tool for inspecting the stack by eye.
add_executable(demo_selfheal ${CMAKE_SOURCE_DIR}/tools/demo_selfheal.c)
target_link_libraries(demo_selfheal PRIVATE hhsdr_core hhsim)

# hh-manet-sim: the multi-node simulation driver. Development tooling only --
# it links the production library plus the test simulator, and is never linked
# into the hh-manet daemon.
add_executable(hh-manet-sim
  ${CMAKE_SOURCE_DIR}/tools/sim/hh_manet_sim.c
  ${CMAKE_SOURCE_DIR}/tools/sim/simui.c)
target_include_directories(hh-manet-sim PRIVATE ${CMAKE_SOURCE_DIR}/tools/sim)
target_link_libraries(hh-manet-sim PRIVATE hhsdr_core hhsim)
set_target_properties(hh-manet-sim PROPERTIES
  RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR})

# hh-manet-telemetry-serve: long-running netsim driver that serves telemetry
# over TCP for the MA-OI GUI integration (docs/GUI-INTEGRATION-PLAN.md).
# Development tooling only -- same status as hh-manet-sim above, never
# linked into the hh-manet daemon. Reuses simui.c only for node-id naming.
add_executable(hh-manet-telemetry-serve
  ${CMAKE_SOURCE_DIR}/tools/sim/telemetry_serve.c
  ${CMAKE_SOURCE_DIR}/tools/sim/telemetry_server.c
  ${CMAKE_SOURCE_DIR}/tools/sim/simui.c)
target_include_directories(hh-manet-telemetry-serve PRIVATE ${CMAKE_SOURCE_DIR}/tools/sim)
target_link_libraries(hh-manet-telemetry-serve PRIVATE hhsdr_core hhsim)
set_target_properties(hh-manet-telemetry-serve PROPERTIES
  RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR})
