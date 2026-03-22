import { Component, signal } from '@angular/core';
import { RouterOutlet } from '@angular/router';
import { RedactService } from './redact-service';
import { setThrowInvalidWriteToSignalError } from '@angular/core/primitives/signals';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
@Component({
  selector: 'app-root',
  imports: [RouterOutlet, CommonModule, FormsModule],
  templateUrl: './app.html',
  styleUrl: './app.css'
})
export class App {
  protected readonly title = signal('redact-app'); 

  selectedFile!: File;
  prompt = "";

  constructor(private redactService: RedactService){}

  onFileSelect(event: any){
    this.selectedFile = event.target.files[0];
  }

  upload(){

    this.redactService.uploadFile(this.selectedFile,
       this.prompt).subscribe(res => {

            console.log(this.selectedFile);
            console.log(this.prompt);

        const blob = new Blob([res], {type: 'application/pdf'});

        const url = window.URL.createObjectURL(blob);

        window.open(url);

       })
  }

}
