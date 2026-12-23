# Flash Infineon PSOC Edge E84 (PSE84) using upstream openocd.
#
# Upstream openocd neither knows this mcu nor its flash. However:
# * KitProg3 is a standard CMSIS-DAP probe.
# * 'PSE84_SMIF.FLM' (part of 'firmware.zip') is a standard CMSIS flash algorithm:
#   It is loaded into RAM and its functions are called one by one.
#
# Called from 'util_mcu_psoc_edge.py' which creates 'params.tcl':
#   FLM(..)    offsets of the functions in 'flm.bin', page size, sector size
#   SEGMENTS   list of {address size filename}
#
# The addresses and the reset procedure are taken from the Infineon openocd:
#   https://github.com/Infineon/openocd: scripts/target/infineon/cat1d

adapter driver cmsis-dap
transport select swd
adapter speed 4000

source [find target/swj-dp.tcl]
source params.tcl

swj_newdap pse84 cpu -expected-id 0
dap create pse84.dap -chain-position pse84.cpu -adiv6
target create pse84.cm33 cortex_m -dap pse84.dap -ap-num 0xF0002000 -work-area-phys 0x34000000 -work-area-size 0x8000
# Secure, privileged access
pse84.dap apsel 0xF0002000
pse84.dap apcsw 0xBB000000
pse84.cm33 cortex_m reset_config sysresetreq

# Core registers
set AIRCR 0xE000ED0C
set CFSR  0xE000ED28
set SFSR  0xE000EDE4
set DEMCR 0xE000EDFC
set DSCSR 0xE000EE08
# PERI->PPC->CTL: bit 0: illegal access: 0: ignored, 1: bus error
set PPC_CTLS {0x52020000 0x54020000}

# RAM (secure alias): breakpoint | algorithm .. stack | data to be programmed
set RAM    0x34000000
set ALGO   [expr {$RAM + 0x100}]
set STACK  [expr {$RAM + 0x20000}]
set BUFFER [expr {$RAM + 0x20000}]

proc read32 {address} {
    return [lindex [read_memory $address 32 1] 0]
}

proc read_register {name} {
    return [dict get [get_reg $name] $name]
}

# DSCSR.CDS: current domain is secure
proc is_secure {} {
    return [expr {([read32 $::DSCSR] & 0x10000) != 0}]
}

# Reset the mcu and halt the CM33 in secure state: It is halted in the boot rom, the flash is not mapped yet.
proc halt_secure {} {
    halt
    # TRCENA, VC_CORERESET: halt after reset
    mww $::DEMCR 0x01000001
    # System reset. Do not just reset the CM33: The flash controller has to be reset too.
    # The reset interrupts the connection: openocd logs an error which has to be ignored.
    set level [lindex [debug_level] end]
    debug_level -1
    catch {mww $::AIRCR 0x05FA0004}
    debug_level $level
    sleep 300
    catch {pse84.cm33 arp_examine}
    pse84.cm33 arp_poll
    pse84.cm33 arp_poll
    halt
    mww $::DEMCR 0x01000000

    if {![is_secure]} {
        error "CM33 is not in secure state"
    }
}

proc load_algorithm {} {
    foreach address $::PPC_CTLS {
        catch {mww $address [expr {[read32 $address] & ~1}]}
    }
    # 'bkpt': The functions of the algorithm return to this address
    mww $::RAM 0xBE00BE00
    load_image flm.bin $::ALGO bin
}

# Call a function of the flash algorithm. Return value 0: success
proc call {name {r0 0} {r1 0} {r2 0}} {
    set_reg [list \
        r0 $r0 r1 $r1 r2 $r2 \
        r9 [expr {$::ALGO + $::FLM(data)}] \
        msplim_s 0 control 0 primask 1 \
        msp $::STACK sp $::STACK \
        lr [expr {$::RAM | 1}] \
        pc [expr {$::ALGO + $::FLM($name)}] \
        xpsr 0x01000000]
    resume
    wait_halt 20000

    if {([read_register pc] & ~1) != $::RAM} {
        error [format "%s(0x%x): crashed: CFSR=0x%08x SFSR=0x%08x" $name $r0 [read32 $::CFSR] [read32 $::SFSR]]
    }
    set ret [read_register r0]
    if {$ret != 0} {
        error [format "%s(0x%x): returned %s" $name $r0 $ret]
    }
}

proc flash_segments {} {
    foreach segment $::SEGMENTS {
        lassign $segment address size filename

        call Init $address 0 1
        set sector [expr {$address / $::FLM(sector_size) * $::FLM(sector_size)}]
        while {$sector < $address + $size} {
            echo [format "Erase sector 0x%08x" $sector]
            call EraseSector $sector
            incr sector $::FLM(sector_size)
        }
        call UnInit 1

        echo [format "Program 0x%08x, %d bytes" $address $size]
        load_image $filename $::BUFFER bin
        call Init $address 0 2
        for {set offset 0} {$offset < $size} {incr offset $::FLM(page_size)} {
            call ProgramPage [expr {$address + $offset}] $::FLM(page_size) [expr {$::BUFFER + $offset}]
        }
        call UnInit 2
    }
}

# Leave the boot rom and halt at the reset handler of the application: Now the flash is mapped.
proc run_to_application {} {
    mww $::DEMCR 0x01000001
    for {set i 0} {$i < 3} {incr i} {
        resume
        wait_halt 5000
        set pc [read_register pc]
        if {$pc < 0x12000000 || $pc >= 0x12011000} {
            mww $::DEMCR 0x01000000
            return
        }
    }
    error "The application was not started by the boot rom: pc=$pc"
}

proc verify_segments {} {
    halt_secure
    run_to_application
    foreach segment $::SEGMENTS {
        lassign $segment address size filename
        echo [format "Verify 0x%08x, %d bytes" $address $size]
        verify_image $filename $address bin
    }
}

proc flash_pse84 {} {
    init
    halt_secure
    load_algorithm
    flash_segments
    verify_segments
    reset run
    echo "Flashing succeeded"
}
