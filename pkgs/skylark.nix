{
  lib,
  rustPlatform,
  makeWrapper,
  git,
  ripgrep,
  # The upstream repository at the tag to build; the version is read from its Cargo.toml.
  src,
}:
rustPlatform.buildRustPackage (finalAttrs: {
  pname = "skylark";
  inherit ((lib.importTOML "${src}/Cargo.toml").workspace.package) version;
  inherit src;

  cargoLock.lockFile = "${src}/Cargo.lock";

  cargoBuildFlags = [
    "--package"
    "skylark"
  ];

  nativeBuildInputs = [ makeWrapper ];
  nativeCheckInputs = [
    git
    ripgrep
  ];

  # skylark shells out to git and rg through PATH. Appending keeps whichever versions are already on
  # PATH in charge and only fills in when they're missing.
  postInstall = ''
    wrapProgram $out/bin/skylark \
      --suffix PATH : ${
        lib.makeBinPath [
          git
          ripgrep
        ]
      }
  '';

  # The agent skill from the same source tree, so it always documents the installed binary.
  passthru.skill = "${finalAttrs.src}/skills/skylark";

  meta = {
    description = "Codebase intelligence CLI for agents";
    homepage = "https://github.com/BnJam/skylark";
    license = lib.licenses.mit;
    mainProgram = "skylark";
  };
})
