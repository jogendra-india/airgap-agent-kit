AIRGAP AGENT BUNDLE

A coding agent, a model server and an open model for Linux on x86_64.
Installing and running it needs no network.

Install:

  ./install.sh --expect FINGERPRINT

FINGERPRINT is the long number that "airgap-kit pack" printed on the connected
machine. Carry it separately from this drive, on paper for example. Without
--expect the installer still finds damaged files, but it cannot tell whether
someone replaced the whole bundle.

If the drive was mounted "noexec", start it with: bash install.sh

Then:

  airgap-agent check       test the files, the model and the network isolation
  airgap-agent             open the agent in the current directory
  airgap-agent help        everything else

What is inside, where each part came from and its licence: files/manifest.json
and files/LICENSES.
