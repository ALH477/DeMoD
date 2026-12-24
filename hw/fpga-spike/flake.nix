# SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
{
  description = "DeMoD RISC-V + FPGA feasibility spike devShell (phases 1-4)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/1e69be93f90631933f1b6cb823bc985c152d2575";
  };

  outputs = { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; };
      py = pkgs.python3.withPackages (ps: [ ps.numpy ps.scipy ]);
    in
    {
      devShells.${system}.default = pkgs.mkShell {
        packages = [
          pkgs.faust
          pkgs.verilator
          pkgs.gcc
          pkgs.iverilog
          pkgs.yosys
          pkgs.sox
          pkgs.reuse
          pkgs.gnumake
          py
        ];
      };
    };
}
