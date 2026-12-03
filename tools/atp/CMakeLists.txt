# ---------------------------------------------------------------------------
# ATP/BIT evidence tooling (see README.md). Development and test tooling only:
# nothing here is linked into, or installed with, a production target.
# ---------------------------------------------------------------------------

# Golden-capture generator for the Wireshark dissector. Links the production
# codec on purpose — the point is to check the dissector against the real
# encoder and decoder, not against a copy of the layout.
add_executable(hh_wire_pcapgen wireshark/hh_wire_pcapgen.c)
target_link_libraries(hh_wire_pcapgen PRIVATE hhsdr_core)

if(HH_BUILD_TESTS)
  # Dissector vs C codec, plus atp-decode.sh evidence on the same capture.
  # Needs tshark (with Lua) and jq on the build host; exits 77 without them,
  # which ctest reports as skipped rather than passed.
  #
  # The netns traffic self-test (selftest/netns-selftest.sh) is deliberately
  # NOT registered: it moves real traffic for ~45 s, and ctest stays fast and
  # deterministic.
  add_test(NAME check_dissector
    COMMAND sh ${CMAKE_CURRENT_SOURCE_DIR}/wireshark/check-dissector.sh
            $<TARGET_FILE:hh_wire_pcapgen> ${CMAKE_CURRENT_BINARY_DIR}/dissector)
  set_tests_properties(check_dissector PROPERTIES SKIP_RETURN_CODE 77)

  # PDU v2 dissector against the spec examples and a capture from hh-slot-sim.
  add_test(NAME check_pdu_dissector
    COMMAND sh ${CMAKE_CURRENT_SOURCE_DIR}/wireshark/check-pdu-dissector.sh
            $<TARGET_FILE:hh-slot-sim> ${CMAKE_CURRENT_BINARY_DIR}/pdu-dissector)
  set_tests_properties(check_pdu_dissector PROPERTIES SKIP_RETURN_CODE 77)

  # atp-radioctl.sh against the real radiod and radioctl binaries: the public
  # CLI path the architecture requires test automation to use. Needs jq.
  add_test(NAME check_atp_radioctl
    COMMAND sh ${CMAKE_CURRENT_SOURCE_DIR}/selftest/radioctl-selftest.sh
            $<TARGET_FILE:radiod> $<TARGET_FILE:radioctl>
            ${CMAKE_CURRENT_BINARY_DIR}/radioctl)
  set_tests_properties(check_atp_radioctl PROPERTIES SKIP_RETURN_CODE 77)

  # atp-ocpi.sh (board data-path checks, OSL-SQA-TCS-002-EX1) against fixture
  # logs and a fake /sys and /proc, once with host tools and once with
  # BusyBox's, since the board runs BusyBox. Needs jq and busybox.
  add_test(NAME check_atp_ocpi
    COMMAND sh ${CMAKE_CURRENT_SOURCE_DIR}/opencpi/selftest/ocpi-selftest.sh
            ${CMAKE_CURRENT_BINARY_DIR}/ocpi)
  set_tests_properties(check_atp_ocpi PROPERTIES SKIP_RETURN_CODE 77)

  # atp_metrics.py (run metrics CSV and plot) against a tiny recorded fixture.
  # Standard library only; the plot check is skipped if matplotlib is absent.
  find_program(HH_PYTHON3 python3)
  if(HH_PYTHON3)
    add_test(NAME atp_metrics_unit
      COMMAND ${HH_PYTHON3} -m unittest discover -s tests
      WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR})
    set_tests_properties(atp_metrics_unit PROPERTIES
      ENVIRONMENT "PYTHONDONTWRITEBYTECODE=1;PYTHONPATH=${CMAKE_CURRENT_SOURCE_DIR}:${CMAKE_CURRENT_SOURCE_DIR}/tests")
  else()
    message(STATUS "python3 not found: atp_metrics_unit not registered")
  endif()
endif()
