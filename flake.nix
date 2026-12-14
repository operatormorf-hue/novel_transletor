{
  description = "Novel Translator — локальний застосунок для літературного перекладу";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forSystems = nixpkgs.lib.genAttrs systems;
    in {
      packages = forSystems (system:
        let
          pkgs = import nixpkgs { inherit system; };
          python = pkgs.python3Packages;
          app = python.buildPythonApplication {
            pname = "novel-translator";
            version = "0.3.1";
            src = self;
            pyproject = true;
            build-system = [ python.setuptools ];
            dependencies = with python; [ lxml jsonschema pyside6 ];
            nativeBuildInputs = [ pkgs.qt6.wrapQtAppsHook ];
            buildInputs = [ pkgs.qt6.qtbase pkgs.qt6.qtwayland ];
            dontWrapQtApps = true;
            preFixup = ''
              makeWrapperArgs+=( "''${qtWrapperArgs[@]}" )
            '';
            doCheck = true;
            checkPhase = ''
              runHook preCheck
              export QT_QPA_PLATFORM=offscreen
              export HOME="$(mktemp -d)"
              python -m unittest discover -s tests -v
              runHook postCheck
            '';
            pythonImportsCheck = [ "novel_translator" ];
          };
        in { default = app; novel-translator = app; });
      apps = forSystems (system: {
        default = {
          type = "app";
          program = "${self.packages.${system}.default}/bin/novel-translator";
        };
      });
      devShells = forSystems (system:
        let
          pkgs = import nixpkgs { inherit system; };
          python = pkgs.python3.withPackages (ps: with ps; [ lxml jsonschema pyside6 setuptools ]);
        in {
          default = pkgs.mkShell {
            packages = [ python pkgs.git ];
            QT_PLUGIN_PATH = "${pkgs.qt6.qtbase}/${pkgs.qt6.qtbase.qtPluginPrefix or "lib/qt-6/plugins"}:${pkgs.qt6.qtwayland}/${pkgs.qt6.qtbase.qtPluginPrefix or "lib/qt-6/plugins"}";
          };
        });
    };
}
